"""Generate the wiki fact tables (src/wiki/facts/<id>.json) from the game configs, read-only through git.

Usage: python tools/wiki/facts.py [--smp-ref REF] [--kit-ref REF] [--dun-ref REF] [--out DIR]
Configs are read only with `git show <sha>:<path>` (never the working tree, never a deny-list path). Odds, weights,
chances and pity never reach a cell: those keys are never read, a "15% chance" in a description loses its number, and a
final guard aborts on any cell that still matches the deny list. Gear tables (gear-*) print the item lore as it is,
proc chances included (owner ruling 2026-11-22), and are exempt from that one deny term only.
"""
import argparse
import fnmatch
import hashlib
import json
import math
import pathlib
import os
import re
import shutil
import subprocess
import sys

import yaml

SMP_REPO = "F:/Work/minecraft/mc-server"
KIT_REPO = "F:/Work/minecraft/mc-kit"
DUNGEONS_REPO = "F:/Work/minecraft/chromatic-dungeons"  # tools/hw_gear.py, the Heartwood gear catalogue
REFS = {"smp": "origin/main", "kit": "origin/main", "dungeons": "main"}
SITE = pathlib.Path(__file__).resolve().parents[2]
OUT = SITE / "src/wiki/facts"
DENY = pathlib.Path(__file__).with_name("deny.json")
RENDERED = pathlib.Path(__file__).with_name("rendered_icons.json")  # item id -> model, written by render_models.py
# The spec's lists, used until U1's deny.json exists.
SPEC_TERMS = [r"\bodds\b", r"\bweight", r"\bpity\b", r"drop rate", r"\d+(\.\d+)?\s?%\s?chance", r"/caa\b",
              r"/chelp\b", r"/lp\b", r"/grant\b", r"\bpermission node", r"chromatic\.[a-z]+\.[a-z]+", r"\bgrim\b",
              r"anticheat", r"anti-dupe", r"\bdupe\b", r"\bexploit", r"\bseal\b", r"\bops?\.json", r"\brcon\b",
              r"\bpayout", r"\bprize pool"]
SPEC_PATHS = ["plugins/LuckPerms/*", "plugins/Votifier/*", "plugins/*Tebex*/*", "plugins/DiscordSRV/*",
              "plugins/*/database.yml"]
# A config value under one of these keys must never show; "chance to ..." in prose is fine, "chance: 30" is not.
KEY_GUARD = re.compile(r"\b(weight|pity|permission)s?\b|\bchances?\s*[:=]\s*\d|/gems?\s+(give|take|balance)\b", re.I)

COLOUR = re.compile(r"[&§](#[0-9a-f]{6}|x([&§][0-9a-f]){6}|[0-9a-fk-or])|\{#[0-9a-f]{6}\}|<[^<>]*>|%[a-z_-]+%", re.I)
CHANCE = re.compile(r"\b(?:(a|an)\s+)?\d+(?:\.\d+)?\s?%\s?(chance)|\b(chance)\s+of\s+\d+(?:\.\d+)?\s?%", re.I)
SMALL = {"of", "the", "and", "on", "in"}
ROMAN = ["0", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"]


class ShapeError(Exception):
    pass


def need(d, key, where, typ=None):
    if not isinstance(d, dict) or key not in d or (typ and not isinstance(d[key], typ)):
        raise ShapeError(f"{where}: key '{key}' missing or not {typ.__name__ if typ else 'present'}")
    return d[key]


SMALL_CAPS = str.maketrans("ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡʏᴢ", "abcdefghijklmnopqrstuvwyz")


def clean(text):
    """Colour codes and tags off; small-caps letters folded to plain ones, each folded word capitalised."""
    text = COLOUR.sub("", str(text)).replace("\\n", " ")
    folded = text.translate(SMALL_CAPS)
    if folded != text:
        text = " ".join(f.capitalize() if f != o else f for f, o in zip(folded.split(), text.split()))
    return " ".join(text.split())


def no_chance(text, removed):
    """Drop the number from a stated percentage chance; removed[0] counts the edits."""
    def sub(m):
        removed[0] += 1
        word = m.group(2) or m.group(3)
        if m.start() == 0:
            return word[0].upper() + word[1:].lower()
        return "a chance" if m.group(2) else word.lower()
    return CHANCE.sub(sub, text)


def name(item_id):
    words = str(item_id).split(":")[-1].replace("_", " ").replace("-", " ").lower().split()
    return " ".join(w if i and w in SMALL else w.capitalize() for i, w in enumerate(words))


def roman(n):
    if n <= 0:
        return str(n)
    out = ""
    for value, numeral in ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"),
                           (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        out += numeral * (n // value)
        n %= value
    return out


def enchant_list(enchants, where):
    if not isinstance(enchants, dict):
        raise ShapeError(f"{where}: enchants is not a map")
    return [f"{name(k)} {roman(int(v))}" for k, v in enchants.items()]


def item_text(it, where):
    base = name(need(it, "material", where, str))
    if it.get("potion"):
        base += f" of {potion(it['potion'])}"
    parts = ([base] if it.get("name") else []) + enchant_list(it.get("enchants") or {}, where)
    text = (clean(it["name"]) if it.get("name") else base) + (f" ({', '.join(parts)})" if parts else "")
    return text + (f" x{it['amount']}" if it.get("amount", 1) > 1 else "")


def potion(p):
    if p.startswith("strong_"):
        return name(p[7:]) + " II"
    if p.startswith("long_"):
        return name(p[5:]) + " (long)"
    return name(p)


def counted(texts):
    """Identical entries become one with a count, first-seen order kept."""
    seen = {}
    for t in texts:
        seen[t] = seen.get(t, 0) + 1
    return [t if n == 1 else f"{t} x{n}" for t, n in seen.items()]


def loadout(kit, where):
    items = [item_text(it, f"{where}.items") for it in kit.get("items") or []]
    armor = kit.get("armor") or {}
    if not isinstance(armor, dict):
        raise ShapeError(f"{where}: armor is not a map")
    pieces = [(slot, armor[slot]) for slot in ("helmet", "chestplate", "leggings", "boots") if slot in armor]
    mats = [need(p, "material", f"{where}.armor.{slot}", str) for slot, p in pieces]
    if len(pieces) == 4 and len({(m.split("_")[0], str(p.get("enchants")), str(p.get("trim")))
                                 for m, (_, p) in zip(mats, pieces)}) == 1:
        p = pieces[0][1]
        ench = enchant_list(p.get("enchants") or {}, where)
        text = name(p["material"].split("_")[0]) + " armour" + (f" ({', '.join(ench)})" if ench else "")
        if p.get("trim"):
            text += f", {name(p['trim']['pattern'])} trim in {name(p['trim']['material'])}"
        arm = [text]
    else:
        arm = [item_text(p, f"{where}.armor.{slot}") for slot, p in pieces]
    out = counted(items) + arm
    if not out:
        raise ShapeError(f"{where}: kit has no items or armor")
    return ", ".join(out)


class Row(list):
    """A table row that also carries its icon (a vanilla material or None); compares like a plain list."""
    def __init__(self, cells, icon=None):
        super().__init__(cells)
        self.icon = icon


ICON = re.compile(r"^[a-z0-9_]+$")
SNBT_ID = re.compile(r'\bid:"(?:minecraft:)?([a-z0-9_]+)"')


def icon(material):
    """A config material as an icon id: lower snake case, minecraft: dropped; None when it is not a plain material."""
    if not material:
        return None
    m = str(material).lower().split(":")[-1] if str(material).lower().startswith("minecraft:") else str(material).lower()
    return m if ICON.match(m) else None


def key_icon(key):
    """The material of a crate key's item, from its SNBT."""
    m = SNBT_ID.findall(str(((key.get("item") or {}).get("item") or {}).get("Data", {}).get("Value", "")))
    return m[-1] if m else None


# ---------------------------------------------------------------- SMP

APPLIES = {"ALL_SWORD": "Swords", "ALL_AXE": "Axes", "ALL_PICKAXE": "Pickaxes", "ALL_SPADE": "Shovels",
           "ALL_SHOVEL": "Shovels", "ALL_HOE": "Hoes", "ALL_ARMOR": "All armour", "ALL_HELMET": "Helmets",
           "ALL_CHESTPLATE": "Chestplates", "ALL_LEGGINGS": "Leggings", "ALL_BOOTS": "Boots", "ALL_TOOLS": "Tools",
           "BOW": "Bows", "CROSSBOW": "Crossbows", "TRIDENT": "Tridents", "FISHING_ROD": "Fishing rods",
           "ELYTRA": "Elytra", "MACE": "Maces", "SHIELD": "Shields", "NETHERITE_SPEAR": "Netherite spears"}
ARMOUR = {"ALL_ARMOR", "ALL_HELMET", "ALL_CHESTPLATE", "ALL_LEGGINGS", "ALL_BOOTS", "ELYTRA"}
TOOLS = {"ALL_PICKAXE", "ALL_SPADE", "ALL_SHOVEL", "ALL_TOOLS"}
GEAR_TITLES = {"weapons": "Weapon enchants", "ranged": "Bow, crossbow and trident enchants",
               "armour": "Armour enchants", "tools": "Tool enchants", "hoes": "Hoe enchants",
               "fishing": "Fishing rod enchants", "chromatic": "Chromatic gear enchants",
               "halloween": "Halloween gear enchants", "christmas": "Christmas gear enchants"}
ENCHANT_COLUMNS = ["Enchant", "Max level", "Applies to", "What it does"]


def gear_of(e, applies):
    group = str(e.get("group", "")).upper()
    if group in ("CHROMATIC", "HALLOWEEN", "CHRISTMAS"):  # built into that gear, never a book
        return group.lower()
    a = set(applies)
    if "FISHING_ROD" in a:
        return "fishing"
    if "ALL_HOE" in a:
        return "hoes"
    if a & TOOLS or "MINING" in str(e.get("type", "")):
        return "tools"
    if a & ARMOUR:
        return "armour"
    if a <= {"BOW", "CROSSBOW", "TRIDENT"}:
        return "ranged"
    return "weapons"


def build_enchants(ench, upgrades):
    """-> ({gear: rows}, removed, skipped_ids). Max level is the Upgrade bench cap when the bench sells the enchant."""
    caps = {need(u, "enchant", f"upgrades.yml:upgrades.{k}", str): need(u, "max-level", f"upgrades.yml:upgrades.{k}", int)
            for k, u in need(upgrades, "upgrades", "upgrades.yml", dict).items()}
    tables, removed, skipped = {}, [0], []
    for eid, e in ench.items():
        where = f"enchantments.yml:{eid}"
        applies = need(e, "applies", where, list)
        unknown = [a for a in applies if a not in APPLIES]
        if unknown:
            if "HELD" in str(e.get("type")) and len(unknown) == len(applies):
                skipped.append(eid)  # an off-hand Shard item, not gear
                continue
            raise ShapeError(f"{where}: applies has unknown item {unknown[0]}")
        try:
            top = max(int(lv) for lv in need(e, "levels", where, dict))
        except ValueError:
            raise ShapeError(f"{where}: levels has a key that is not a number or no levels") from None
        if clean(need(e, "description", where, str)).startswith("Internal."):
            continue  # a helper enchant the server marks as on no item
        rows = tables.setdefault(gear_of(e, applies), [])
        gear = next((a.lower() for a in applies if not a.startswith("ALL_")), "enchanted_book")
        rows.append(Row([clean(need(e, "display", where, str)), str(caps.get(eid, top)),
                         ", ".join(dict.fromkeys(APPLIES[a] for a in applies)),
                         no_chance(clean(need(e, "description", where, str)), removed)], gear))
    for rows in tables.values():
        rows.sort(key=lambda r: (r[0].lower(), r[2]))
    return tables, removed[0], skipped


def duration(seconds):
    if seconds == 0:
        return "None"
    for unit, size in (("d", 86400), ("h", 3600), ("min", 60), ("s", 1)):
        if seconds % size == 0:
            return f"{seconds // size} {unit}"


RANK_KIT = re.compile(r"^(vip|mvp)(plus)?$")
TOOL_ALIAS = re.compile(r"^(wood|wooden|stone|iron|gold|golden|diamond|netherite)(sword|shovel|pickaxe|axe|hoe)$")
CRATEKEY = re.compile(r"^/cratekey give \{USERNAME\} (\w+) (\d+)$")
PRISM = re.compile(r"^/prism give \{USERNAME\} (\d+)$")


def build_smp_kits(kits, keys):
    """Essentials kits.yml -> rows. One-time kits (delay < 0) and kits that only run other commands are left out."""
    rows = []
    for kid, k in need(kits, "kits", "Essentials/kits.yml", dict).items():
        where = f"Essentials/kits.yml:kits.{kid}"
        delay = need(k, "delay", where, int)
        if delay < 0:
            continue
        contents, item_icons, key_icons = [], [], []
        for line in need(k, "items", where, list):
            line = str(line).strip()
            if line.startswith("/"):
                m, p = CRATEKEY.match(line), PRISM.match(line)
                if m:
                    if m.group(1) not in keys:
                        raise ShapeError(f"{where}: key '{m.group(1)}' has no objects/key/{m.group(1)}.yml")
                    n = int(m.group(2))
                    key_icons.append(key_icon(keys[m.group(1)]))
                    contents.append(clean(keys[m.group(1)]["display"]["name"]) + (f" x{n}" if n > 1 else ""))
                elif p:
                    contents.append(f"{int(p.group(1)):,} Prism Shards")
                continue  # other commands (books, messages) are not items
            tokens = line.split()
            alias = TOOL_ALIAS.match(tokens[0].lower())
            item = {"material": f"{alias.group(1)}_{alias.group(2)}" if alias else tokens[0], "enchants": {}}
            for t in tokens[1:]:
                if t.isdigit():
                    item["amount"] = int(t)
                elif t.startswith("name:"):
                    item["name"] = t[5:].replace("_", " ")
                elif ":" in t and not t.startswith("lore:"):
                    ench, _, lvl = t.partition(":")
                    item["enchants"][ench] = int(lvl)
            contents.append(item_text(item, where))
            item_icons.append(icon(item["material"]))
        if not contents:
            continue
        rank = RANK_KIT.match(kid)
        title = (rank.group(1).upper() + ("+" if rank.group(2) else "")) if rank else name(kid)
        rows.append(Row([title, f"/kit {kid}", duration(delay), ", ".join(counted(contents))], next(filter(None, item_icons + key_icons), None)))  # first real item, else the key
    return rows


SNBT_TEXT = re.compile(r"""text:(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""")
TRIM = re.compile(r"^Trim (\w+)$|^(\w+) Armor Trim(?: Smithing Template)?$")  # the listing's game name has no "Smithing Template"


def snbt_custom_name(value):
    """The custom name inside an SNBT item, or None."""
    at = value.find('"minecraft:custom_name":')
    if at < 0:
        return None
    depth, i = 0, at + len('"minecraft:custom_name":')
    for j in range(i, len(value)):
        depth += {"{": 1, "[": 1, "}": -1, "]": -1}.get(value[j], 0)
        if depth == 0 and value[j] in "}],":
            break
    return "".join(a or b for a, b in SNBT_TEXT.findall(value[i:j + 1])).strip() or None


def reward_name(r, where):
    """ExcellentCrates 7: the preview name; when the preview shows the item itself, its custom name if it has one."""
    preview = need(r, "preview", where, dict)
    if preview.get("use_item_data"):
        custom = snbt_custom_name(str(((preview.get("icon") or {}).get("Data") or {}).get("Value", "")))
        if custom:
            return clean(custom)
    text = re.sub(r" X(\d+)$", r" x\1", clean(need(preview, "name", f"{where}.preview", str)))
    # The stack size lives on the given item, not in the preview name; a name that already counts is left alone.
    items = list(((r.get("items") or {}).get("item_list") or {}).values())
    count = re.search(r"\bcount:(\d+)", str(((items[0] or {}).get("Data") or {}).get("Value", ""))) if len(items) == 1 else None
    n = r.get("count", int(count.group(1)) if count else 0)  # ec_from_loot sets the parsed top-level count
    if n > 1 and not re.search(r"\bx\d+$|^\d+x\b|^[\d,]+ ", text):
        text += f" x{n}"
    return text[:r.get("max_len")]  # bounded on the crates.yml path only (ec_from_loot sets max_len)


def build_smp_crates(crates, rewards, keys):
    """ExcellentCrates 7 objects/ layout. A crate with no placed block cannot be opened and is left out."""
    rows = []
    for file, c in crates.items():
        cid, where = file[:-4], f"ExcellentCrates/objects/crate/{file}"
        positions = need(need(c, "blocks", where, dict), "positions", f"{where}:blocks", dict)
        if not any(positions.values()):
            continue
        key_names = []
        for kid in need(need(c, "key_requirements", where, dict), "keys", f"{where}:key_requirements", dict):
            if kid not in keys:
                raise ShapeError(f"{where}: key '{kid}' has no objects/key/{kid}.yml")
            key_names.append(clean(need(need(keys[kid], "display", f"key/{kid}.yml", dict), "name",
                                        f"key/{kid}.yml:display", str)))
        names = []
        for rid, ref in need(need(c, "rewards", where, dict), "reward_list", f"{where}:rewards", dict).items():
            reward_id = need(ref, "reward_id", f"{where}:rewards.reward_list.{rid}", str)
            if reward_id not in rewards.get(cid, {}):
                raise ShapeError(f"{where}: reward '{reward_id}' has no objects/reward/{cid}/{reward_id}.yml")
            names.append(reward_name(rewards[cid][reward_id], f"reward/{cid}/{reward_id}.yml"))
        if not names:
            raise ShapeError(f"{where}: rewards.reward_list is empty")
        trims = [m.group(1) or m.group(2) for m in map(TRIM.match, names) if m]
        names = [n for n in names if not TRIM.match(n)] + ([f"Armour trims ({', '.join(trims)})"] if trims else [])
        title = clean(need(need(c, "display", where, dict), "name", f"{where}:display", str))
        kicon = next(filter(None, (key_icon(keys[k]) for k in c["key_requirements"]["keys"])), None)
        rows.append(Row([title, ", ".join(key_names), ", ".join(dict.fromkeys(names))], kicon))
    return sorted(rows)


LOOT = "plugins/ChromaticLoot/crates.yml"
LISTING = "plugins/ChromaticLoot/listing.json"  # ChromaticLoot's export of crates.yml: every item fact, never a weight
MAX_TEXT = 256  # characters per name on the new path


class Unread:
    """A plain YAML scalar SnakeYAML reads as a number or date in a form other than plain decimal: neither text nor a
    count anywhere the wiki reads one, so it is refused there."""
    def __init__(self, text):
        self.text = text

    def __repr__(self):
        return self.text

    def __eq__(self, other):
        return isinstance(other, Unread) and other.text == self.text

    def __hash__(self):
        return hash(self.text)


SNAKE_NUMBER = (r"[-+]?0b_*[01][01_]*|[-+]?0_*[0-7][0-7_]*|[-+]?(?:0|[1-9][0-9_]*)|[-+]?0x_*[0-9a-fA-F][0-9a-fA-F_]*"
                r"|[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+|[-+]?[0-9][0-9_]*\.[0-9_]*(?:[eE][-+]?[0-9]+)?|[-+]?[0-9][0-9_]*[eE][-+]?[0-9]+"
                r"|[-+]?\.[0-9_]+(?:[eE][-+]?[0-9]+)?|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*|[-+]?\.(?:inf|Inf|INF)"
                r"|\.(?:nan|NaN|NAN)|[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}(?:[Tt]|[ \t]+)[0-9]{1,2}:[0-9]{2}"
                r":[0-9]{2}(?:\.[0-9]*)?(?:[ \t]*(?:Z|[-+][0-9]{1,2}(?::[0-9]{2})?))?")


class LootLoader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
    """crates.yml with plain scalars typed as SnakeYAML (the game's reader) types them."""
    yaml_implicit_resolvers = {}


def loot_keys(node, path, seen=None):
    """Map keys are ids too: a key the game reads as anything but text (a number, boolean, null or date), or the same
    text twice in one mapping (SnakeYAML would keep the last), is refused naming where it sits."""
    seen = set() if seen is None else seen
    if id(node) in seen:  # an alias already walked
        return
    seen.add(id(node))
    if isinstance(node, yaml.MappingNode):
        here, keys = " / ".join(path) or "top level", set()
        for k, v in node.value:
            if k.tag != "tag:yaml.org,2002:merge":
                if not isinstance(k, yaml.ScalarNode) or k.tag != "tag:yaml.org,2002:str":
                    raise ShapeError(f"crates.yml: {here}: the key {getattr(k, 'value', k)} is not text to the game "
                                     "(a number, boolean, null or date)")
                if k.value in keys:
                    raise ShapeError(f"crates.yml: {here}: the key {k.value} is written twice")
                keys.add(k.value)
            loot_keys(v, path + [str(k.value)], seen)
    elif isinstance(node, yaml.SequenceNode):
        for v in node.value:
            eid = [x.value for k, x in v.value if k.value == "id"] if isinstance(v, yaml.MappingNode) else []
            loot_keys(v, path + [f"entry {eid[0]}"] if eid else path, seen)


for _tag, _pattern in (("null", "~|null|Null|NULL|"), ("bool", "yes|Yes|YES|no|No|NO|true|True|TRUE|false|False|FALSE|on|On|ON|off|Off|OFF"),
                       ("int", SNAKE_NUMBER), ("merge", "<<")):
    LootLoader.add_implicit_resolver(f"tag:yaml.org,2002:{_tag}", re.compile(rf"^(?:{_pattern})\Z"), None)
LootLoader.add_constructor("tag:yaml.org,2002:int", lambda loader, node: int(v) if re.fullmatch(
    r"-?(?:0|[1-9][0-9]*)", v := loader.construct_scalar(node)) else Unread(v))


# Shown text: the characters and MiniMessage tag forms the real crates.yml uses, under which clean() is the text the
# game renders. A configured name or lore line may hold those tags; literal component text may hold none.
HEX = "#[0-9A-Fa-f]{6}"
TEXT_TAGS = re.compile(rf"<(?:/?(?:{HEX}|b|bold|i|gray|white)|gradient:{HEX}:{HEX}|/gradient)>")
TEXT_CHARS = re.compile("[ A-Za-z0-9$%'()*+,\\-./:?’“”•◈✦ɢɪɴʀʙʜʟᴀᴄᴅᴇᴋᴍᴏᴘᴛᴜᴠᴡᴢꜱ]*")


def grammar(text, where, what, tags):
    bare = TEXT_TAGS.sub("", text) if tags else text
    if what.endswith("name") and not clean(text):
        raise ShapeError(f"{where}: the {what} is blank")
    if not TEXT_CHARS.fullmatch(bare):
        raise ShapeError(f"{where}: the {what} has a character or tag the wiki does not read")
    opened = []  # a closer must close the innermost open tag of its form (the game shows any other closer as text)
    for t in TEXT_TAGS.findall(text) if tags else []:
        if t[1] != "/":
            opened.append(t[1:-1].split(":")[0])
        elif (opened.pop() if opened else None) != t[2:-1]:
            raise ShapeError(f"{where}: the {what} has a closing tag {t} that closes no open tag")
    if re.search(r"%[a-z_-]+%", bare, re.I):
        raise ShapeError(f"{where}: the {what} has a %placeholder% the wiki does not fill")
    # small caps fold to a capitalised word; mixed with plain letters or a hyphen the fold would change the name
    if what.endswith("name") and bare.translate(SMALL_CAPS) != bare and re.search("[A-Za-z-]", bare):
        raise ShapeError(f"{where}: the {what} mixes small caps with plain letters or a hyphen")


COUNTED = re.compile(r"\bx\d+$|^\d+x\b|^[\d,]+ ")  # a name that already says how many


CURRENCY_ICON = re.compile(r"(minecraft:)?[a-z0-9_]+")
ID = re.compile(r"[a-z0-9][a-z0-9_]*")  # the real file has 200_claim_blocks; a SnakeYAML number is never text here


def whole(v):
    """limit.global, openings, weights: a whole number the game holds as an int, at least 1."""
    return type(v) is int and 1 <= v <= 2147483647


def list_of(ok):
    return lambda v: isinstance(v, list) and all(map(ok, v))


def is_text(v):
    return isinstance(v, str)


def is_id(v):
    return isinstance(v, str) and bool(ID.fullmatch(v))


def is_icon(v):
    return isinstance(v, str) and bool(CURRENCY_ICON.fullmatch(v))


def is_map(v):
    return isinstance(v, dict)


# The keys each level of crates.yml may carry and the type of each; True marks a required key. Any other key is a
# ShapeError (K7 Amendment 6 point 1). The store reads the same table.
LOOT_SHAPES = {
    "file": {"currencies": (is_map, True), "rarities": (list_of(is_text), False), "crates": (is_map, True),
             "blocks": (list_of(is_map), False)},
    "currency": {"provider": (is_text, True), "name": (is_text, True), "icon": (is_icon, False)},
    "crate": {"name": (is_text, True), "currency": (is_id, True), "price": (lambda v: type(v) is int and v == 1, True),
              "open_event": (lambda v: type(v) is bool, False), "pool": (lambda v: list_of(is_map)(v) and len(v) > 0, True), "milestones": (is_map, False),
              "open_many": (lambda v: list_of(whole)(v) and len(v) > 0, False),
              "retired": (lambda v: type(v) is bool, False)},  # read, no output change (9j)
    "entry": {"id": (is_id, True), "name": (is_text, False), "icon": (is_icon, True), "rarity": (is_text, True),
              "weight": (whole, True), "broadcast": (lambda v: type(v) is bool, False), "grants": (list_of(is_text), False),
              "pick": (list_of(is_map), False), "limit": (is_map, False), "display": (is_text, False),
              "lore": (list_of(is_text), False), "needs_slot": (lambda v: type(v) is bool, False)},  # read, no output change
    "limit": {"global": (whole, False)},
    "milestones": {"repeatable": (lambda v: type(v) is bool, False), "steps": (list_of(is_map), False)},
    "step": {"openings": (whole, True), "reward": (is_id, True)},
    "pick": {"weight": (whole, True), "grants": (list_of(is_text), True)},
    "block": {"world": (is_text, True), "x": (lambda v: type(v) is int, True), "y": (lambda v: type(v) is int, True),
              "z": (lambda v: type(v) is int, True), "crate": (is_id, True)},
}


# K7 Amendments 9e / 9f: listing.json's one shape table, the exporter's field list (K6d), the store's LISTING_SHAPE. Each
# record has exactly these keys, each value exactly this JSON type (bool is not int here); walked before any fact is read.
# A path names the crate and reward ids (crates[<id>].rewards[<id>]), so every refusal says where.
MC_ID = re.compile(r"minecraft:[a-z0-9_]+")  # the tools build names and icons from these ids (9h)
HIDDEN_ID = re.compile(r"minecraft:[a-z0-9_/.]+")  # never a name, icon or path
ITEM_MODEL = re.compile(r"[a-z0-9_]+:[a-z0-9_]+(/[a-z0-9_]+)*")


def record(fields):
    def ok(v, at):
        if type(v) is not dict:
            raise ShapeError(f"{at} is not an object")
        for k in v:
            if k not in fields:
                raise ShapeError(f"{at}.{k} is not a field the exporter writes")
        for k, test in fields.items():
            if k not in v:
                raise ShapeError(f"{at}.{k} is missing")
            if not test(v[k], f"{at}.{k}"):
                raise ShapeError(f"{at}.{k} is not of the type the exporter writes")
        return True
    return ok


def each(test):
    return lambda v, at: type(v) is list and all(
        test(x, f"{at}[{x['id'] if type(x) is dict and type(x.get('id')) is str else i + 1}]") for i, x in enumerate(v))


def or_none(test):
    return lambda v, at: v is None or test(v, at)


def by_kind(kinds):
    """A grant record typed by its kind; any other kind has no fields to match."""
    return lambda v, at: record(kinds[v["kind"]] if type(v) is dict and type(v.get("kind")) is str and v["kind"] in kinds
                                else {"kind": lambda *_: False})(v, at)


def is_type(t):
    return lambda v, *_: type(v) is t


def is_mc_id(v, *_):
    return type(v) is str and bool(MC_ID.fullmatch(v))


LISTING_ITEM = {
    "count": lambda v, *_: whole(v) and v <= 99,  # the game's stack limit (9h)
    "custom_name": is_type(bool), "glint": is_type(bool),
    "hidden": each(lambda v, *_: type(v) is str and bool(HIDDEN_ID.fullmatch(v))),
    "id": is_mc_id, "item_model": or_none(lambda v, *_: type(v) is str and bool(ITEM_MODEL.fullmatch(v))), "lore": each(is_type(str)), "name": is_type(str),
    "enchantments": lambda v, *_: type(v) is dict and all(is_mc_id(k) and type(lv) is int and 1 <= lv <= 255 for k, lv in v.items()),
    "model_data": lambda v, *_: v is None or (type(v) in (int, float) and math.isfinite(v)), "obfuscated": is_type(bool),
    "spawner_mobs": or_none(each(is_mc_id)),
    "stored_enchantments": lambda v, *_: v == {} and type(v) is dict,  # 9e.2: listing stored enchantments is a later change
    "tooltip_hidden": is_type(bool), "trim": or_none(record({"material": is_mc_id, "pattern": is_mc_id})),
}
LISTING_GRANT = {"item": {**LISTING_ITEM, "kind": is_type(str)}, "command": {"kind": is_type(str)}}  # a pick never nests (9f)
LISTING_SHAPE = record({
    "crates": each(record({
        "block": is_type(bool), "currency": record({"id": is_type(str), "key": is_type(bool), "name": is_type(str)}),
        "id": is_type(str), "name": is_type(str),
        "rewards": each(record({
            "display": or_none(record(LISTING_ITEM)), "id": is_type(str), "name": is_type(str), "obfuscated": is_type(bool),
            "grants": each(by_kind({**LISTING_GRANT, "pick": {"kind": is_type(str), "options": each(each(by_kind(LISTING_GRANT)))}})),
        })),
    })),
    "crates_sha256": is_type(str), "minecraft": is_type(str), "schema": lambda v, *_: type(v) is int and v == 1,
})


def shape(v, level, where):
    if not isinstance(v, dict):
        raise ShapeError(f"{where} is not a mapping")
    for k, x in v.items():
        if k not in LOOT_SHAPES[level]:
            raise ShapeError(f"{where}: {k} is not a key the wiki reads")
        if not LOOT_SHAPES[level][k][0](x):
            raise ShapeError(f"{where}: {k} {x!r} is not of the type the wiki reads")
    for k, (_, required) in LOOT_SHAPES[level].items():
        if required and k not in v:
            raise ShapeError(f"{where}: {k} is missing")


def id_text(k):
    """A map key as the game's config section names it (Bukkit keys are text: yes -> true)."""
    return str(k).lower() if isinstance(k, bool) else str(k)


def loot_yaml(e, where):
    """The crates.yml side of one pool entry: its YAML shape and text."""
    at = f"{where}.pool.{id_text(e.get('id')) if isinstance(e, dict) else e}"
    shape(e, "entry", at)
    if "limit" in e:
        shape(e["limit"], "limit", f"{at}.limit")
    for i, p in enumerate(e.get("pick") or []):
        shape(p, "pick", f"{at}.pick.{i + 1}")
    grants = e.get("grants") or []
    for g in grants + [g for p in e.get("pick") or [] for g in p["grants"]]:
        if not g.startswith(("command:", "item:")):
            raise ShapeError(f"{at}: grant {g!r} is neither command: nor item:")
    if "name" in e:
        grammar(e["name"], at, "name", True)
    for line in e.get("lore") or []:
        grammar(line, at, "lore line", True)


def loot_entry(e, where, lr):
    """One pool entry -> (id, the reward shape the builders read). Every item fact (name, count, gear) is the listing
    record lr's (shape-checked), never read from SNBT (K7 Amendment 9)."""
    eid = id_text(e.get("id"))
    at = f"{where}.pool.{eid}"
    grants = e.get("grants") or []
    # Membership: the same reward, with the same grant kinds, as crates.yml says.
    kinds = lambda gs: [["pick", [kinds(o) for o in g["options"]]] if g["kind"] == "pick" else g["kind"] for g in gs]  # noqa: E731
    want = [g.split(":")[0] for g in grants]
    if "pick" in e:
        want.append(["pick", [[g.split(":")[0] for g in p["grants"]] for p in e["pick"]]])
    if lr is None or lr["id"] != eid or kinds(lr["grants"]) != want:
        raise ShapeError(f"{LISTING}: {at}: reward {eid} is not in the listing as crates.yml has it "
                         f"(listing: {lr and lr['id']}); the rewards, their order or their grants differ")
    if "item" in want and "command" in want:
        raise ShapeError(f"{at}: mixes item: and command: grants; the wiki lists one kind")
    display = lr["display"]
    for x in [lr, display, *[o for g in lr["grants"] for o in (sum(g["options"], []) if g["kind"] == "pick" else [g])]]:
        if x is None or x.get("kind") == "command":
            continue
        if not clean(x["name"]):
            raise ShapeError(f"{at}: {LISTING} gives a blank name")
        if x.get("obfuscated"):
            raise ShapeError(f"{at}: {LISTING} marks obfuscated text, which the game shows scrambled")
        # The game hides the tooltip, lore, or enchantments the item carries; the wiki would show them.
        hidden = x.get("hidden") or []
        if x.get("tooltip_hidden") or "minecraft:lore" in hidden or ("minecraft:enchantments" in hidden and x.get("enchantments")):
            raise ShapeError(f"{at}: the item hides its tooltip, lore or enchantments; the wiki would show them")
    grammar(lr["name"], at, "name", False)  # listing text is literal text: it may hold no markup
    if display:
        grammar(display["name"], at, "display name", False)
        if not any("%" in clean(line) for line in display["lore"]):  # a lore quoting a rate is dropped whole, never shown
            for line in display["lore"]:
                grammar(line, at, "display lore line", False)
    shown = clean(lr["name"])
    items = [g for g in lr["grants"] if g["kind"] == "item"]
    count = items[0]["count"] if len(items) == 1 else 0  # several items: no count (the old reader's rule)
    if count > 1 and COUNTED.search(shown):
        raise ShapeError(f"{at}: the name {shown} already counts, and the entry gives {count}")
    if "%" in shown:  # the owner's no-rates rule, as the store's validate step (9e.4)
        raise ShapeError(f"{at}: the name {shown} has a %; no rates on the wiki")
    gear = None
    if len(items) == 1 and items[0]["custom_name"] and items[0]["enchantments"]:  # named gear: the gear tables' row
        grammar(items[0]["name"], at, "gear name", False)
        if "%" in items[0]["name"]:
            raise ShapeError(f"{at}: the gear name has a %; no rates on the wiki")
        gear = (clean(items[0]["name"])[:MAX_TEXT], ", ".join(f"{name(k)} {roman(v)}" for k, v in items[0]["enchantments"].items()),
                items[0]["id"].split(":")[-1])
    return eid, {"preview": {"name": shown}, "max_len": MAX_TEXT, "count": count,
                 "commands": {"bundles": {"0": {"commands": [g[8:] for g in grants if g.startswith("command:")]}}},
                 "gear": gear}


def ec_from_loot(loot, listing, sha=None):
    """ChromaticLoot crates.yml with its listing.json as the ExcellentCrates 7 shapes the crate and gear builders read:
    (crate files, rewards per crate, keys). From crates.yml only names, grants and blocks are read, never a weight; item
    facts are the listing's. A pick entry's bundles are not read (it promises none). sha: the sha256 of the crates.yml
    bytes the listing must name (None: not checked here)."""
    shape(loot, "file", "crates.yml")
    for i, b in enumerate(loot.get("blocks") or []):
        shape(b, "block", f"crates.yml:blocks.{i + 1}")
    keys, providers = {}, {}
    for key, k in loot["currencies"].items():
        kid, where = id_text(key), f"crates.yml:currencies.{id_text(key)}"
        if not ID.fullmatch(kid):
            raise ShapeError(f"{where}: the id is not lower-case text")
        shape(k, "currency", where)
        grammar(k["name"], where, "name", True)
        keys[kid], providers[kid] = {"display": {"name": k["name"]}}, k["provider"]
        if "icon" in k:  # key art as the store reads it
            keys[kid]["item"] = {"item": {"Data": {"Value": f'{{id:"{k["icon"]}"}}'}}}  # the shape key_icon reads
    placed = {b["crate"] for b in loot.get("blocks") or []}
    for key, c in loot["crates"].items():
        cid, where = id_text(key), f"crates.yml:crates.{id_text(key)}"
        if not ID.fullmatch(cid):
            raise ShapeError(f"{where}: the id is not lower-case text")
        shape(c, "crate", where)
        kid = c["currency"]
        if kid not in keys:
            raise ShapeError(f"{where}: currency '{kid}' is not in currencies")
        if providers[kid] != "key":
            raise ShapeError(f"{where}: is priced in {kid}, which is not a key; the wiki lists key crates only")
        grammar(c["name"], where, "name", True)
        if "%" in clean(c["name"]) + clean(loot["currencies"][kid]["name"]):  # the crate and key cells (9e.4)
            raise ShapeError(f"{where}: the crate or key name has a %; no rates on the wiki")
        for e in c["pool"]:
            loot_yaml(e, where)
    for kid, k in loot["currencies"].items():  # a key that prices no crate still reaches the smp-kits cells (9h.2)
        if "%" in clean(k["name"]):
            raise ShapeError(f"crates.yml:currencies.{id_text(kid)}: the name has a %; no rates on the wiki")
    LISTING_SHAPE(listing, LISTING)
    if sha is not None and listing["crates_sha256"] != sha:
        raise ShapeError(f"{LISTING} is stale: its crates_sha256 {listing['crates_sha256']} is not {sha}, the sha256 of {LOOT}")
    ids = [id_text(k) for k in loot["crates"]]
    if [c["id"] for c in listing["crates"]] != ids:
        raise ShapeError(f"{LISTING}: its crates {', '.join(c['id'] for c in listing['crates'])} are not those of crates.yml, "
                         f"in order: {', '.join(ids)}")
    listed = {c["id"]: c["rewards"] for c in listing["crates"]}
    crates, rewards = {}, {}
    for key, c in loot["crates"].items():
        cid, where, kid = id_text(key), f"crates.yml:crates.{id_text(key)}", c["currency"]
        rewards[cid] = {}
        lrs = listed[cid]
        if len(lrs) > len(c["pool"]):
            raise ShapeError(f"{LISTING}: crate {cid} reward {lrs[len(c['pool'])]['id']} is not in crates.yml")
        for i, e in enumerate(c["pool"]):
            eid, reward = loot_entry(e, where, lrs[i] if i < len(lrs) else None)
            if eid in rewards[cid]:
                raise ShapeError(f"{where}.pool.{eid}: the entry id appears twice")
            rewards[cid][eid] = reward
        if "milestones" in c:
            shape(c["milestones"], "milestones", f"{where}.milestones")
            for i, s in enumerate(c["milestones"].get("steps") or []):
                shape(s, "step", f"{where}.milestones.step {i + 1}")
                if s["reward"] not in rewards[cid]:
                    raise ShapeError(f"{where}: milestone step {i + 1} names entry {s['reward']}, which is not in its pool")
        crates[f"{cid}.yml"] = {"display": {"name": c["name"]},
                                "blocks": {"positions": {"blocks": [cid] if cid in placed else []}},
                                "key_requirements": {"keys": {kid: {}}},
                                "rewards": {"reward_list": {eid: {"reward_id": eid} for eid in rewards[cid]}}}
    priced = {}
    for f, c in crates.items():
        priced.setdefault(next(iter(c["key_requirements"]["keys"])), []).append(f[:-4])
    for kid, cids in priced.items():
        if len(cids) > 1:
            raise ShapeError(f"crates.yml:currencies.{kid}: prices crates {', '.join(cids)}; the wiki lists one crate per key")
    return crates, rewards, keys


def pass_reward(r, where):
    """The reward's name, else the lore line the pass menu shows for it."""
    if r.get("name"):
        return clean(r["name"])
    lines = [clean(x).lstrip("» ") for x in need(r, "lore-addon", f"{where} (no name)", list)]
    if not any(lines):
        raise ShapeError(f"{where}: no name and an empty lore-addon")
    return ", ".join(x for x in lines if x)


CRATEKEY_CMD = re.compile(r"^cratekey give \S+ (\w+) \d+$")


def pass_icon(r, keys):
    """An item reward's first material, or the key a cratekey command gives."""
    for it in (r.get("items") or {}).values():
        return icon(it.get("material"))
    for cmd in r.get("commands") or []:
        m = CRATEKEY_CMD.match(str(cmd))
        if m and m.group(1) in keys:
            return key_icon(keys[m.group(1)])
    return None


def build_pass(pass_, rewards, file, keys=None):
    keys = keys or {}
    rows = []
    for tier, t in need(pass_, "tiers", file, dict).items():
        ids = need(t, "rewards", f"{file}:tiers.{tier}", list)
        names = [pass_reward(need(rewards, str(r), f"rewards.yml (tier {tier} of {file})", dict), f"rewards.yml:{r}")
                 for r in ids]
        rows.append(Row([str(int(tier)), ", ".join(names)],
                        next(filter(None, (pass_icon(rewards[str(r)], keys) for r in ids)), None)))
    return sorted(rows, key=lambda r: int(r[0]))


# ---------------------------------------------------------------- KitPVP

MODES = {"unranked": "Unranked", "ranked": "Ranked", "ffa": "FFA"}


def build_pvp_kits(kits):
    rows = []
    for file, k in kits.items():
        where = f"ChromaticArena/kits/{file}"
        if k.get("soon"):
            continue  # shown as "soon" in game, not playable
        modes = ", ".join(MODES.get(m, name(m)) for m in need(k, "modes", where, list))
        rows.append(Row([clean(need(k, "name", where, str)), modes, loadout(k, where)], icon(k.get("icon"))))
    return sorted(rows)


def build_ffa_kits(ffa):
    rows = []
    for kid, k in need(ffa, "kits", "ffa-kits.yml", dict).items():
        where = f"ffa-kits.yml:kits.{kid}"
        rows.append(Row([clean(need(k, "name", where, str)), name(k.get("category", "kits")), loadout(k, where),
                         f"{need(k, 'price', where, int):,} Prism Coins"], icon(k.get("icon"))))
    return rows


def build_modifiers(mods):
    return [Row([clean(need(m, "name", f"modifiers.yml:pool.{mid}", str)),
                 clean(need(m, "description", f"modifiers.yml:pool.{mid}", str))], icon(m.get("icon")))
            for mid, m in need(mods, "pool", "modifiers.yml", dict).items()]


def build_augments(aug):
    removed, rows = [0], []
    for i, a in enumerate(need(aug, "pool", "augments.yml", list)):
        where = f"augments.yml:pool[{i}]"
        rows.append(Row([clean(need(a, "name", where, str)), name(need(a, "rarity", where, str)),
                         no_chance(clean(" ".join(need(a, "lore", where, list))), removed)], icon(a.get("icon"))))
    return rows, removed[0]


def build_divisions(seasons):
    tiers = sorted(need(seasons, "tiers", "seasons.yml", list), key=lambda t: need(t, "min", "seasons.yml:tiers", int))
    steps = ", ".join(roman(n) for n in range(need(seasons, "divisions", "seasons.yml", int), 0, -1))
    rows = []
    for i, t in enumerate(tiers):
        top = i == len(tiers) - 1
        rating = f"{t['min']} and up" if top else f"{t['min']} to {tiers[i + 1]['min'] - 1}"
        rows.append([clean(need(t, "name", "seasons.yml:tiers", str)), rating, "None" if top else steps])
    return rows


def build_shop(shop):
    rows = []
    for iid, it in need(shop, "items", "shop.yml", dict).items():
        where = f"shop.yml:items.{iid}"
        only = it.get("classes")
        label = clean(need(it, "name", where, str)) + (f" ({', '.join(name(c) for c in only)} only)" if only else "")
        rows.append(Row([label, f"{need(it, 'price', where, int)} gold"], icon(it.get("icon"))))
    gold = lambda xs: ", ".join(str(x) for x in xs) + " gold"
    rows.append(["Weapon upgrade, each tier", gold(need(shop, "weapon-prices", "shop.yml", list))])
    rows.append(["Armour upgrade, each tier", gold(need(shop, "armor-prices", "shop.yml", list))])
    rows.append([f"Weapon enchant level (up to {need(shop, 'enchant-max', 'shop.yml', int)})",
                 f"{need(shop, 'enchant-price', 'shop.yml', int)} gold"])
    anvil = need(shop, "anvil", "shop.yml", dict)
    stats = ", ".join(clean(need(s, "name", "shop.yml:anvil.stats", str)) for s in need(anvil, "stats", "shop.yml:anvil", list))
    rows.append([f"Stat anvil (pick one of {need(anvil, 'offer', 'shop.yml:anvil', int)}: {stats}; "
                 f"up to {need(anvil, 'max', 'shop.yml:anvil', int)} a match)",
                 f"{need(anvil, 'price', 'shop.yml:anvil', int)} gold, each one after costs "
                 f"{need(anvil, 'price-step', 'shop.yml:anvil', int)} more"])
    # shortcut: class-specific weapon/armour price lists (Bulwark, Trident) are not shown; add rows if a page needs them.
    return rows


def build_arsenal(loot, ffa):
    crate = need(need(loot, "crates", "crates.yml", dict), "arsenal", "crates.yml:crates", dict)
    kits = need(ffa, "kits", "ffa-kits.yml", dict)
    by_tier = {r: [] for r in need(loot, "rarities", "crates.yml", list)}
    for i, p in enumerate(need(crate, "pool", "crates.yml:crates.arsenal", list)):
        where = f"crates.yml:crates.arsenal.pool[{i}]"
        reward, rarity = need(p, "reward", where, str), need(p, "rarity", where, str)
        if not reward.startswith("kit:") or reward[4:] not in kits or rarity not in by_tier:
            raise ShapeError(f"{where}: '{reward}' ({rarity}) is not an ffa-kits.yml kit with a known rarity")
        by_tier[rarity].append(clean(kits[reward[4:]]["name"]))
    return [[name(r), ", ".join(ks)] for r, ks in by_tier.items() if ks]


# ---------------------------------------------------------------- Gear (SMP)
# Gear tables print the item's own lore, proc chances included (owner ruling 2026-11-22), so no_chance() is not used
# here and guard() lets gear-* tables through the one deny term below. Weights, drop chances and odds are never read.

GEAR_CHANCE_TERM = r"\d+(\.\d+)?\s?%\s?chance"
GEAR_DASH = re.compile(r"\s+(--|\u2014|\u2013)\s+")
SLOT_ORDER = ["helmet", "chestplate", "leggings", "boots", "weapon"]
GIVEPIECE = re.compile(r"^asets givepiece \S+ (\w+) (\w+)$")
CC_GIVE = re.compile(r"^chromatic give \S+ (\w+)$")
AE_GIVE = re.compile(r"^ae giveitem \S+ (\w+) \d+$")
SNBT_ENCHANTS = re.compile(r'"minecraft:enchantments":\{([^{}]*)\}')
SNBT_LEVEL = re.compile(r'"minecraft:([a-z_]+)":(\d+)')
HW_NAMES = ("SETS", "HEARTGROWN_SETS", "TIER_ENCHANTS", "HEARTGROWN_ENCHANTS", "AE_ENCHANTS", "BRANCH_ID", "BRANCH_NAME",
            "BRANCH_ENCHANTS", "BRANCH_AE", "BRANCH_LORE")
SOCKET_FAMILIES = {"chromatic": "Chromatic", "living_prism": "Living Prism", "zone": "Heartwood zone sets",
                   "heartgrown": "Heartgrown"}
GEM_FEES = {"remove": ("Remove a gem", True), "change-skill": ("Change a gem's skill", True),
            "unlock": ("Unlock a socket", False)}  # (label, multiplied by the tier number), per the gems.yml header


def hw_literals(source):
    """The catalogue literals of chromatic-dungeons tools/hw_gear.py, parsed with ast and never imported or run."""
    import ast
    found = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id in HW_NAMES:
            try:
                found[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                raise ShapeError(f"hw_gear.py: {node.targets[0].id} is not a literal") from None
    missing = [n for n in HW_NAMES if n not in found]
    if missing:
        raise ShapeError(f"hw_gear.py: no literal {missing[0]}")
    return found


def ae_enchant_text(entries, ae_names, where):
    """AE armorSet 'id:level' entries -> 'Protection V, Trophy Hunter I'."""
    out = []
    for e in entries:
        eid, _, lvl = str(e).partition(":")
        if not lvl.isdigit():
            raise ShapeError(f"{where}: enchant '{e}' is not id:level")
        out.append(f"{ae_names.get(eid) or name(eid)} {roman(int(lvl))}")
    return ", ".join(out)


def lore_bonus(lines):
    """The '* ...' lines of a lore (and the lines that wrap them) up to the next blank line; 'Set bonus: ' when the
    lore has a SET BONUS header. 'None' when the lore has no bullet."""
    entries, on, is_set = [], False, False
    for line in map(clean, lines):
        if line.upper() == "SET BONUS":
            on = is_set = True
        elif line.startswith("* "):
            on = True
            entries.append(line[2:])
        elif on and line:
            entries[-1:] = [(entries[-1] + " " if entries else "") + line]
        elif on:
            break
    return ("Set bonus: " if is_set else "") + "; ".join(entries) if entries else "None"


def snbt_texts(value):
    return {a or b for a, b in SNBT_TEXT.findall(str(value))}


def hw_piece_id(texts, hw):
    """A give command's item as a hw_gear id, matched on its unique flavour line; None when it is not Heartwood gear."""
    if hw["BRANCH_LORE"][-1][0][1] in texts:  # the Branch's last lore line
        return hw["BRANCH_ID"]
    for set_name, (*_, pieces) in hw["SETS"].items():
        for slot, piece in pieces.items():
            if piece[3] in texts:
                return ("heartgrown_" if "Heartgrown. " in texts else "") + f"{set_name.lower()}_{slot}"
    return None


def gear_sources(recipes, crates, rewards, loot, ae_by_ia, hw):
    """{item key: set of where it comes from}. Keys: '<Set>/<slot>' for AE pieces, 'ia:<ns:id>' for other ItemsAdder
    items, 'ae:<item>' for AE items, 'hw:<id>' for Heartwood gear, 'reward:<crate>/<reward>' for a crate's own item.
    A crate that is not placed counts as a source with no name, so its items show as no longer obtainable."""
    sources = {}
    ia_key = lambda ia: ae_by_ia.get(ia) or f"ia:{ia}"
    for file, data in recipes.items():
        for rid, r in need(data, "recipes", file, dict).items():
            out = need(r, "output", f"{file}:recipes.{rid}", dict)
            if out.get("itemsadder"):
                sources.setdefault(ia_key(out["itemsadder"]), set()).add("Crafting")
            elif out.get("give"):
                hid = hw_piece_id(snbt_texts(out["give"]), hw)
                if hid:
                    sources.setdefault(f"hw:{hid}", set()).add("Crafting")
    all_recipes = {rid: r for data in recipes.values() for rid, r in data["recipes"].items()}
    for file, c in crates.items():
        cid, where = file[:-4], f"ExcellentCrates/objects/crate/{file}"
        placed = any(need(need(c, "blocks", where, dict), "positions", f"{where}:blocks", dict).values())
        label = clean(need(need(c, "display", where, dict), "name", f"{where}:display", str)) if placed else ""
        for ref in need(need(c, "rewards", where, dict), "reward_list", f"{where}:rewards", dict).values():
            rid = need(ref, "reward_id", where, str)
            r = rewards.get(cid, {}).get(rid)
            if r is None:
                raise ShapeError(f"{where}: reward '{rid}' has no objects/reward/{cid}/{rid}.yml")
            keys = []
            for b in ((r.get("commands") or {}).get("bundles") or {}).values():
                for cmd in b.get("commands") or []:
                    g, cc, ae = GIVEPIECE.match(cmd), CC_GIVE.match(cmd), AE_GIVE.match(cmd)
                    if g:
                        keys.append(f"{g.group(1)}/{g.group(2).lower()}")
                    elif cc and cc.group(1) in all_recipes:
                        keys.append(ia_key(all_recipes[cc.group(1)]["output"].get("itemsadder")))
                    elif ae:
                        keys.append(f"ae:{ae.group(1)}")
            if gear_item(r):
                keys.append(f"reward:{cid}/{rid}")
            for k in keys:
                sources.setdefault(k, set()).add(label)
    for tid, t in need(loot, "tables", "ChromaticDungeons/loot.yml", dict).items():
        for e in t.get("entries") or []:
            for cmd in e.get("commands") or []:
                hid = hw_piece_id(snbt_texts(cmd), hw)
                if hid:
                    sources.setdefault(f"hw:{hid}", set()).add("Heartwood")
    return sources


def obtained(found):
    """'Crafting', then the crates by name, then 'Heartwood'; only unplaced crates -> no longer obtainable."""
    named = sorted(found - {"", "Crafting", "Heartwood"})
    out = (["Crafting"] if "Crafting" in found else []) + named + (["Heartwood"] if "Heartwood" in found else [])
    return ", ".join(out) or "No longer obtainable"


def gear_item(r):
    """A crate reward's own item when it is named gear (a custom name and enchantments), as (snbt, material)."""
    if "gear" in r:  # crates.yml path: read from the parsed item (ec_from_loot)
        return r["gear"]
    items = list(((r.get("items") or {}).get("item_list") or {}).values())
    if len(items) != 1:
        return None
    value = str(((items[0] or {}).get("Data") or {}).get("Value", ""))
    mat = SNBT_ID.findall(value)
    return (value, mat[-1]) if snbt_custom_name(value) and SNBT_ENCHANTS.search(value) and mat else None


def build_ae_family(sets, prefix, ae_names, ia_icons, sources):
    """Every piece of the AE armorSets whose file name starts with prefix and that something hands out."""
    rows = []
    for file in sorted(f for f in sets if f.startswith(prefix)):
        s, set_name = sets[file], file[:-4]
        for slot, p in sorted(need(s, "items", f"armorSets/{file}", dict).items(), key=lambda kv: SLOT_ORDER.index(kv[0])):
            found = sources.get(f"{set_name}/{slot}")
            if found is None:
                continue
            where = f"armorSets/{file}:items.{slot}"
            rows.append(Row([clean(need(p, "name", where, str)), ae_enchant_text(p.get("enchants") or [], ae_names, where),
                             lore_bonus(p.get("lore") or []), obtained(found)],
                            ia_icons.get(p.get("itemsadder")) or icon(s.get("material"))))
    return rows


def build_crate_gear(rewards, cid, sources):
    rows = []
    for rid, r in sorted(rewards.get(cid, {}).items()):
        item = gear_item(r)
        if item and f"reward:{cid}/{rid}" in sources:
            if "gear" in r:
                gear, enchants, mat = item
            else:  # shortcut: the ExcellentCrates SNBT regexes, delete with the old path after the cutover
                levels = SNBT_LEVEL.findall(SNBT_ENCHANTS.search(item[0]).group(1))
                gear, enchants, mat = clean(snbt_custom_name(item[0])), ", ".join(f"{name(e)} {roman(int(lv))}" for e, lv in levels), item[1]
            rows.append(Row([gear, enchants, obtained(sources[f"reward:{cid}/{rid}"])], icon(mat)))
    return rows


def hw_enchants(vanilla, ae, hw):
    return ", ".join([f"{name(k)} {roman(v)}" for k, v in vanilla.items()] +
                     [f"{hw['AE_ENCHANTS'][e][0]} {roman(lv)}" for e, lv in ae])


def build_hw_sets(hw, sources):
    rows = []
    for set_name, (zone, tier, *_, bonus, pieces) in hw["SETS"].items():
        if any(f"hw:{set_name.lower()}_{slot}" in sources for slot in pieces):
            rows.append(Row([f"{set_name} Set", zone, name(tier), bonus], "leather_chestplate"))
    return rows


def build_hw_pieces(hw, sources, heartgrown):
    rows = []
    for set_name, (zone, tier, *_, pieces) in hw["SETS"].items():
        if heartgrown and set_name not in hw["HEARTGROWN_SETS"]:
            continue
        prot, unb = hw["HEARTGROWN_ENCHANTS"] if heartgrown else hw["TIER_ENCHANTS"][tier]
        for slot, (piece, extra, ae, _) in pieces.items():
            hid = ("heartgrown_" if heartgrown else "") + f"{set_name.lower()}_{slot}"
            if f"hw:{hid}" in sources:
                rows.append(Row([("Heartgrown " if heartgrown else "") + piece, f"{set_name} Set",
                                 hw_enchants({"protection": prot, "unbreaking": unb, **extra}, ae, hw),
                                 obtained(sources[f"hw:{hid}"])], f"leather_{slot}"))
    if heartgrown and f"hw:{hw['BRANCH_ID']}" in sources:
        rows.append(Row([hw["BRANCH_NAME"], "None", hw_enchants(hw["BRANCH_ENCHANTS"], hw["BRANCH_AE"], hw),
                         obtained(sources[f"hw:{hw['BRANCH_ID']}"])], "wooden_sword"))
    return rows


def build_shards(sets, ench, ia_icons, sources):
    rows = []
    for file in sorted(f for f in sets if f.startswith("ShardOf")):
        p = need(need(sets[file], "items", f"armorSets/{file}", dict), "weapon", f"armorSets/{file}:items", dict)
        found = sources.get(f"{file[:-4]}/weapon")
        if found is None:
            continue
        eid = str(need(p, "enchants", f"armorSets/{file}:items.weapon", list)[0]).partition(":")[0]
        effect = clean(need(need(ench, eid, "enchantments.yml", dict), "description", f"enchantments.yml:{eid}", str))
        rows.append(Row([clean(need(p, "name", f"armorSets/{file}", str)), effect, obtained(found)], ia_icons.get(p.get("itemsadder"))))
    return rows


def build_made_from(recipes, file, item_names, ia_icons, sources):
    rows = []
    for rid, r in need(recipes, "recipes", file, dict).items():
        out = need(r, "output", f"{file}:recipes.{rid}", dict)
        ia = need(out, "itemsadder", f"{file}:recipes.{rid}.output", str)
        inputs = []
        for i in need(r, "inputs", f"{file}:recipes.{rid}", list):
            item, n = need(i, "item", f"{file}:recipes.{rid}.inputs", str), i.get("amount", 1)
            inputs.append((item_names.get(item) or name(item)) + (f" x{n}" if n > 1 else ""))
        rows.append(Row([clean(need(out, "name", f"{file}:recipes.{rid}.output", str)), ", ".join(inputs),
                         obtained(sources.get(f"ia:{ia}", set()))], ia_icons.get(ia)))
    return rows


def pct(v):
    return f"+{v:g}%"


def build_gem_tiers(gems):
    tiers = list(need(gems, "tiers", "gems.yml", dict).items())
    ratio = need(gems, "combine-ratio", "gems.yml", int)
    rows = []
    for i, (tier, t) in enumerate(tiers):
        where = f"gems.yml:tiers.{tier}"
        combine = f"{ratio} make 1 {name(tiers[i + 1][0])}" if i + 1 < len(tiers) else "Top tier"
        rows.append([name(tier), pct(need(t, "xp", where, (int, float))), pct(need(t, "delving-prism", where, (int, float))), combine])
    return rows


def build_gem_sockets(gems):
    rows = []
    for fam, s in need(gems, "sockets", "gems.yml", dict).items():
        if fam not in SOCKET_FAMILIES:
            raise ShapeError(f"gems.yml:sockets.{fam}: unknown armour family")
        top, open_ = need(s, "max", f"gems.yml:sockets.{fam}", int), need(s, "open", f"gems.yml:sockets.{fam}", int)
        rows.append([SOCKET_FAMILIES[fam], str(top) if top == open_ else f"{top} ({open_} open, {top - open_} to unlock)"])
    return rows


def build_gem_fees(gems):
    rows = []
    for key, cost in need(gems, "fees", "gems.yml", dict).items():
        if key not in GEM_FEES:
            raise ShapeError(f"gems.yml:fees.{key}: unknown fee")
        label, per_tier = GEM_FEES[key]
        rows.append([label, f"{cost:,} Prism" + (" x tier" if per_tier else "")])
    return rows


def build_trackers(ae_config, sources):
    rows = []
    items = need(ae_config, "items", "AdvancedEnchantments/config.yml", dict)
    for tid in ("stattrak", "mobtrak", "blocktrak", "fishtrak"):
        t = need(items, tid, "AdvancedEnchantments/config.yml:items", dict)
        where = f"AdvancedEnchantments/config.yml:items.{tid}"
        counts = clean(need(t, "lore", where, list)[0])
        rows.append(Row([clean(need(t, "name", where, str)), counts[:1].upper() + counts[1:],
                         obtained(sources.get(f"ae:{tid}", set()))], icon(t.get("type"))))
    return rows


# ---------------------------------------------------------------- git + run

class Repo:
    def __init__(self, path, ref, deny_paths):
        self.path, self.deny = path, deny_paths
        self.sha = self.git("rev-parse", "--short", ref).strip()

    def git(self, *args, ok=False):
        r = subprocess.run(["git", "-C", self.path, *args], capture_output=True, text=True, encoding="utf-8")
        if r.returncode and not ok:
            raise ShapeError(f"git {' '.join(args)} in {self.path} failed: {r.stderr.strip()}")
        return r.stdout if not r.returncode else None

    def check(self, path):
        if any(fnmatch.fnmatch(path, g) for g in self.deny):
            raise ShapeError(f"{path} is on the deny list; no tool may read it")

    def text(self, path):
        self.check(path)
        text = self.git("show", f"{self.sha}:{path}", ok=True)
        if text is None:
            raise FileNotFoundError(path)
        return text

    def yaml(self, path):
        if path == LOOT:  # the game's reader: SnakeYAML's types for plain scalars
            try:
                loot_keys(yaml.compose(self.text(path), Loader=LootLoader), [])
                data = yaml.load(self.text(path), Loader=LootLoader)
            except (yaml.YAMLError, RecursionError) as e:  # RecursionError: nested too deeply to parse (9i)
                raise ShapeError(f"{path}: not YAML the wiki reads ({e})") from None
        else:
            data = yaml.load(self.text(path), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
        if not isinstance(data, dict):
            raise ShapeError(f"{path}: top level is not a map")
        return data

    def raw(self, path):
        """The committed bytes (the listing hashes them; text() decodes them)."""
        self.check(path)
        return subprocess.run(["git", "-C", self.path, "show", f"{self.sha}:{path}"], capture_output=True, check=True).stdout

    def need_jar(self, *prefixes):
        """The plugin must be installed at the ref (its jar in plugins/), or the table is not built."""
        if not prefixes:
            return  # a tools repo (chromatic-dungeons): its thunk checks the server's jars itself
        jars = (self.git("ls-tree", "--name-only", f"{self.sha}:plugins") or "").splitlines()
        for prefix in prefixes:
            if not any(j.startswith(prefix) and j.endswith(".jar") for j in jars):
                raise ShapeError(f"no plugins/{prefix}*.jar at {self.sha}: the plugin is not installed, its configs are not live")

    def folder(self, folder, suffix=".yml"):
        self.check(folder + "/")
        out = self.git("ls-tree", "--name-only", f"{self.sha}:{folder}", ok=True)
        if not out:
            raise FileNotFoundError(folder)
        return {f: self.yaml(f"{folder}/{f}") for f in sorted(out.split()) if f.endswith(suffix)}


def loot_listing(smp):
    """listing.json at the same ref as crates.yml, parsed; ec_from_loot checks its shape and its crates_sha256."""
    try:
        return json.loads(smp.text(LISTING))
    except FileNotFoundError:
        raise ShapeError(f"{LISTING} is missing at {smp.sha}; export it with lootadmin export listing") from None
    except (ValueError, RecursionError) as e:  # RecursionError: nested too deeply to parse (9h.3)
        raise ShapeError(f"{LISTING} is not JSON ({e})") from None


def loot_layout(smp):
    """None when the ref has no crates.yml, else a cached thunk -> ec_from_loot(crates.yml, listing.json). The new file is
    the whole truth: an ExcellentCrates crate it lacks is not listed, and the log names it."""
    if smp.git("cat-file", "-e", f"{smp.sha}:{LOOT}", ok=True) is None:
        return None
    cache = []

    def read():
        if not cache:
            cache.append(ec_from_loot(smp.yaml(LOOT), loot_listing(smp), hashlib.sha256(smp.raw(LOOT)).hexdigest()))
            old = smp.git("ls-tree", "--name-only", f"{smp.sha}:plugins/ExcellentCrates/objects/crate", ok=True) or ""
            gone = sorted(f[:-4] for f in old.split() if f.endswith(".yml") and f not in cache[0][0])
            if gone:
                print(f"{LOOT} is the crate list; not listed (ExcellentCrates files only): {', '.join(gone)}", file=sys.stderr)
        return cache[0]
    return read


def tables(smp, kit, dun):
    """Yield (id, title, repo, source, jars that must be installed, thunk -> (columns, rows, removed))."""
    ae, arena = "plugins/AdvancedEnchantments", "plugins/ChromaticArena"

    ec = "plugins/ExcellentCrates/objects"
    # shortcut: the ExcellentCrates reading (keys, crates below) stays until the ChromaticLoot cutover is on mc-server main; delete it then.
    keys = lambda: {f[:-4]: v for f, v in smp.folder(f"{ec}/key").items()}
    loot = loot_layout(smp)
    if loot:
        keys = lambda: loot()[2]
    yield ("enchants", "", smp, f"{ae}/enchantments.yml", ("AdvancedEnchantments-", "ChromaticCrafting"),
           lambda: build_enchants(smp.yaml(f"{ae}/enchantments.yml"), smp.yaml("plugins/ChromaticCrafting/upgrades.yml")))
    yield ("smp-kits", "Kits", smp, "plugins/Essentials/kits.yml", ("EssentialsX-",), lambda: (
           ["Kit", "Command", "Cooldown", "Contents"], build_smp_kits(smp.yaml("plugins/Essentials/kits.yml"), keys()), 0))

    def crates():
        if loot:
            return ["Crate", "Key", "Can contain"], build_smp_crates(*loot()), 0
        found = smp.folder(f"{ec}/crate")
        rewards = {f[:-4]: {r[:-4]: v for r, v in smp.folder(f"{ec}/reward/{f[:-4]}").items()} for f in found}
        return ["Crate", "Key", "Can contain"], build_smp_crates(found, rewards, keys()), 0
    # 7.x reads objects/; the crates/ and keys/ folders beside it are 6.x leftovers.
    yield ("smp-crates", "Crates", smp, LOOT if loot else f"{ec}/crate", () if loot else ("ExcellentCrates-7.",), crates)
    for track, title in (("free", "Battle Pass: free track"), ("premium", "Battle Pass: Chroma track")):
        path = f"plugins/BattlePass/passes/{track}.yml"
        yield (f"battlepass-{track}", title, smp, path, ("BattlePass-",), lambda path=path: (["Tier", "Reward"],
               build_pass(smp.yaml(path), smp.yaml("plugins/BattlePass/rewards.yml"), path, keys()), 0))
    ca = ("ChromaticArena.jar",)
    yield ("pvp-kits", "Kits", kit, f"{arena}/kits", ca, lambda: (["Kit", "Modes", "Loadout"],
           build_pvp_kits(kit.folder(f"{arena}/kits")), 0))
    yield ("pvp-ffa-kits", "FFA kits", kit, f"{arena}/ffa-kits.yml", ca, lambda: (["Kit", "Tab", "Loadout", "Cost"],
           build_ffa_kits(kit.yaml(f"{arena}/ffa-kits.yml")), 0))
    yield ("pvp-modifiers", "Arena modifiers", kit, f"{arena}/modifiers.yml", ca, lambda: (["Modifier", "What it does"],
           build_modifiers(kit.yaml(f"{arena}/modifiers.yml")), 0))
    yield ("pvp-augments", "Arena augments", kit, f"{arena}/augments.yml", ca, lambda: (["Augment", "Rarity", "What it does"],
           *build_augments(kit.yaml(f"{arena}/augments.yml"))))
    yield ("pvp-divisions", "Ranked tiers", kit, f"{arena}/seasons.yml", ca, lambda: (["Tier", "Rating", "Divisions"],
           build_divisions(kit.yaml(f"{arena}/seasons.yml")), 0))
    yield ("pvp-shop", "Arena shop", kit, f"{arena}/shop.yml", ca, lambda: (["Item", "Price"],
           build_shop(kit.yaml(f"{arena}/shop.yml")), 0))
    yield ("pvp-arsenal-crate", "Arsenal Crate", kit, "plugins/ChromaticLoot/crates.yml", ca + ("ChromaticLoot.jar",), lambda: (["Tier", "Contents"],
           build_arsenal(kit.yaml("plugins/ChromaticLoot/crates.yml"), kit.yaml(f"{arena}/ffa-kits.yml")), 0))
    yield from gear_tables(smp, dun, loot)


def ia_path(ns):
    return f"plugins/ItemsAdder/contents/{ns}/configs/{ns}.yml"


def gear_tables(smp, dun, loot=None):
    ae, cc, ec = "plugins/AdvancedEnchantments", "plugins/ChromaticCrafting", "plugins/ExcellentCrates/objects"
    rec = f"{cc}/recipes"
    cache = {}

    def ctx():
        """Everything the gear tables share, read once."""
        if not cache:
            sets = smp.folder(f"{ae}/armorSets")
            ia = {}
            for ns in ("chromatic", "living_prism", "halloween", "christmas", "shards", "clusters"):
                try:
                    ia[ns] = smp.yaml(ia_path(ns))
                except FileNotFoundError:  # a namespace not on this ref yet; its gear table is skipped below
                    pass
            ia_items = {f"{ns}:{iid}": it for ns, d in ia.items() for iid, it in need(d, "items", f"ItemsAdder {ns}.yml", dict).items()}
            # A flat item texture is the item's picture; a 3D model is drawn by render_models.py (listed in RENDERED);
            # anything else shows its vanilla material.
            rendered = json.loads(RENDERED.read_text(encoding="utf-8")) if RENDERED.exists() else {}
            ia_icons = {k: (k.split(":")[1] if ((it.get("resource") or {}).get("texture") or (it.get("graphics") or {}).get("texture")
                                                or k.split(":")[1] in rendered)
                            else icon((it.get("resource") or {}).get("material") or it.get("material"))) for k, it in ia_items.items()}
            recipes = {f: smp.yaml(f"{rec}/{f}.yml") for f in ("gear", "zone_sets", "shards", "clusters", "apex")}
            if loot:
                crates, rewards, _ = loot()
            else:  # shortcut: ExcellentCrates until the ChromaticLoot cutover is on mc-server main; delete it then.
                crates = smp.folder(f"{ec}/crate")
                rewards = {f[:-4]: {r[:-4]: v for r, v in smp.folder(f"{ec}/reward/{f[:-4]}").items()} for f in crates}
            ae_by_ia = {p["itemsadder"]: f"{f[:-4]}/{slot}" for f, s in sets.items()
                        for slot, p in (s.get("items") or {}).items() if isinstance(p, dict) and p.get("itemsadder")}
            hw = hw_literals(dun.text("tools/hw_gear.py"))
            names = {k: clean(it.get("display_name", "")) for k, it in ia_items.items()}
            names.update({r["output"]["itemsadder"]: clean(r["output"]["name"]) for d in recipes.values()
                          for r in d["recipes"].values() if r["output"].get("itemsadder") and r["output"].get("name")})
            cache.update(ia=ia, sets=sets, ia_icons=ia_icons, recipes=recipes, rewards=rewards, hw=hw, names=names,
                         ench=smp.yaml(f"{ae}/enchantments.yml"),
                         sources=gear_sources(recipes, crates, rewards, smp.yaml("plugins/ChromaticDungeons/loot.yml"), ae_by_ia, hw))
            cache["ae_names"] = {k: clean(v.get("display", k)) for k, v in cache["ench"].items() if isinstance(v, dict)}
        return cache

    def hw_ctx():
        smp.need_jar(*jars, "ChromaticDungeons")
        return ctx()

    jars = ("AdvancedEnchantments-", "ChromaticCrafting", "ItemsAdder_") + (() if loot else ("ExcellentCrates-7.",))
    piece_cols = ["Piece", "Enchants", "Bonus", "Obtained"]
    def family(prefix, ns):
        if ns not in ctx()["ia"]:
            raise FileNotFoundError(ia_path(ns))
        return piece_cols, build_ae_family(ctx()["sets"], prefix, ctx()["ae_names"], ctx()["ia_icons"], ctx()["sources"]), 0

    for tid, title, prefix, ns in (("gear-chromatic", "Chromatic gear", "Chromatic", "chromatic"),
                                   ("gear-living-prism", "Living Prism gear", "LivingPrism", "living_prism"),
                                   ("gear-halloween", "Halloween gear", "Halloween", "halloween"),
                                   ("gear-christmas", "Christmas gear", "Christmas", "christmas")):
        yield (tid, title, smp, f"{ae}/armorSets", jars, lambda prefix=prefix, ns=ns: family(prefix, ns))
    hwsrc = "tools/hw_gear.py"
    yield ("gear-heartwood-sets", "Heartwood zone sets", dun, hwsrc, (), lambda: (
           ["Set", "Area", "Tier", "Set bonus"], build_hw_sets(hw_ctx()["hw"], ctx()["sources"]), 0))
    yield ("gear-heartwood-pieces", "Heartwood zone set pieces", dun, hwsrc, (), lambda: (
           ["Piece", "Set", "Enchants", "Obtained"], build_hw_pieces(hw_ctx()["hw"], ctx()["sources"], False), 0))
    yield ("gear-heartgrown", "Heartgrown armour and the Branch of Heartwood", dun, hwsrc, (), lambda: (
           ["Piece", "Set", "Enchants", "Obtained"], build_hw_pieces(hw_ctx()["hw"], ctx()["sources"], True), 0))
    for tid, title, cid in (("gear-corrupted", "Corrupted gear", "chroma_crate"), ("gear-voter", "Voter armour", "vote_crate")):
        yield (tid, title, smp, LOOT if loot else f"{ec}/reward/{cid}", jars, lambda cid=cid: (["Piece", "Enchants", "Obtained"],
               build_crate_gear(ctx()["rewards"], cid, ctx()["sources"]), 0))
    yield ("gear-shards", "Shards", smp, f"{ae}/armorSets", jars, lambda: (["Shard", "Effect", "Obtained"],
           build_shards(ctx()["sets"], ctx()["ench"], ctx()["ia_icons"], ctx()["sources"]), 0))
    for tid, title, f in (("gear-clusters", "Clusters", "clusters"), ("gear-prisms", "Apex prisms", "apex")):
        yield (tid, title, smp, f"{rec}/{f}.yml", jars, lambda f=f: (["Item", "Made from", "Obtained"], build_made_from(
               ctx()["recipes"][f], f"{f}.yml", ctx()["names"], ctx()["ia_icons"], ctx()["sources"]), 0))
    gems = f"{cc}/gems.yml"
    yield ("gear-gem-tiers", "Gem tiers", smp, gems, ("ChromaticCrafting",), lambda: (
           ["Tier", "XP bonus", "Delving Prism bonus", "Combine"], build_gem_tiers(smp.yaml(gems)), 0))
    yield ("gear-gem-sockets", "Gem sockets", smp, gems, ("ChromaticCrafting",), lambda: (
           ["Armour", "Sockets"], build_gem_sockets(smp.yaml(gems)), 0))
    yield ("gear-gem-fees", "Gem fees", smp, gems, ("ChromaticCrafting",), lambda: (
           ["Action", "Cost"], build_gem_fees(smp.yaml(gems)), 0))
    yield ("gear-trackers", "Trackers", smp, f"{ae}/config.yml", jars, lambda: (
           ["Tracker", "Counts", "Obtained"], build_trackers(smp.yaml(f"{ae}/config.yml"), ctx()["sources"]), 0))
    yield from dungeon_tables(smp, dun, ctx)


# ---------------------------------------------------------------- Heartwood drops (ChromaticDungeons)
# Names, lore and which loot table hangs on which mob or crate, nothing else: weights, rolls, amounts, key-drop chances,
# crate guarantee and bonus tiers, Luck, pity and the damage share are never read.

SPECIAL_KIND = re.compile(r'^\s*([A-Z_]+)\(Material\.([A-Z0-9_]+), "([^"]*)", "([^"]*)"\)[,;]', re.M)
DIFFICULTIES = ["EASY", "MEDIUM", "HARD", "VERY_HARD"]
TROPHY_ICON = "zombie_head"  # every trophy shows the zombie head, the skinned ones too (no renders of those)
GEAR_FAMILIES = {"chromatic": "Chromatic gear", "living_prism": "Living Prism gear"}


def special_kinds(java):
    """SpecialItems.java's enum Kind as {id: (material, name, lore)}, read as text and never compiled."""
    kinds = {k.lower(): (m.lower(), n, lore) for k, m, n, lore in SPECIAL_KIND.findall(java)}
    if not kinds or '" Trophy"' not in java or '"<dark_gray>Dungeon only."' not in java:
        raise ShapeError("SpecialItems.java: no Kind entries, trophy name or 'Dungeon only.' line")
    return kinds


def build_hw_drops(d):
    """The four Heartwood drop tables -> {id: rows}. d holds the parsed files (see dungeon_tables): mobs, loot, areas,
    camps, crates (by file), keys, config, mythic (mob -> display name), names and icons (item key -> ...), cc_items,
    recipes (file -> recipes.yml data), hw (hw_gear.py literals), kinds (special_kinds)."""
    tables = need(d["loot"], "tables", "loot.yml", dict)
    mobs = {m: v for m, v in d["mobs"].items() if m.startswith("hw_") and isinstance(v, dict)}  # Heartwood ids: hw_<mob>
    contracts = need(d["config"], "contracts", "ChromaticDungeons/config.yml", dict)
    zones, resin = need(contracts, "zones", "config.yml:contracts", dict), need(contracts, "resin", "config.yml:contracts", str)
    cooldowns = (d["config"].get("special") or {}).get("cooldown-seconds") or {}
    camps = {f[:-4]: c for f, c in d["camps"].items()}
    crates = {f[:-4]: c for f, c in d["crates"].items()}

    def entries(mob):
        loot = mobs[mob].get("loot") or []
        for tid in [loot] if isinstance(loot, str) else loot:
            if tid not in tables:
                raise ShapeError(f"mobs.yml:{mob}: loot table '{tid}' is not in loot.yml")
            yield from need(tables[tid], "entries", f"loot.yml:tables.{tid}", list)

    def display(mob):
        if mob not in d["mythic"]:
            raise ShapeError(f"{mob}: no MythicMobs Display in packs/Heartwood/Mobs")
        return d["mythic"][mob]

    def special(sid):
        if sid.startswith("head_"):
            return f"{display(sid[5:])} Trophy"
        if sid not in d["kinds"]:
            raise ShapeError(f"loot.yml: special:{sid} is not a SpecialItems Kind")
        return d["kinds"][sid][1]

    def set_of(snbt):
        hid = hw_piece_id(snbt_texts(snbt), d["hw"])
        return next((f"{s} Set" for s in d["hw"]["SETS"] if hid and hid.startswith(f"{s.lower()}_")), None)

    def crate_label(cid):
        c = crates.get(f"{cid}")
        if c is None:
            raise ShapeError(f"camp crate '{cid}' has no ChromaticDungeons/crates/{cid}.yml")
        return clean(need(c, "display", f"crates/{cid}.yml", str))

    # What each material is used for, from the /craft recipes; a zone item feeds one set, Resin all of them.
    uses = {resin: ["Contract fee"]}
    for file, data in d["recipes"].items():
        for rid, r in need(data, "recipes", file, dict).items():
            out = need(r, "output", f"{file}:recipes.{rid}", dict)
            label = (set_of(out["give"]) if out.get("give") else
                     GEAR_FAMILIES.get(str(out.get("itemsadder", "")).split(":")[0]) or ("Spawners" if out.get("spawner-type") else None))
            for i in need(r, "inputs", f"{file}:recipes.{rid}", list):
                if label and label not in uses.setdefault(str(i.get("item")), []):
                    uses[i["item"]].append(label)
    zone_items = {i for i, u in uses.items() if i != resin and any(x.endswith(" Set") for x in u)}
    for u in uses.values():
        sets = [x for x in u if x.endswith(" Set")]
        if len(sets) > 1:
            u[u.index(sets[0])] = "Zone sets"
            u[:] = [x for x in u if x not in sets]

    # The main areas: every area with a boss camp, easiest first, in the contracts' zone order within a difficulty.
    areas = []
    for file, a in d["areas"].items():
        aid, where = file[:-4], f"areas/{file}"
        area_camps = [camps[c] for c in need(a, "camps", where, list) if c in camps]
        bosses = [c["boss"]["mob"] for c in area_camps if (c.get("boss") or {}).get("mob")]
        if len(bosses) > 1:
            raise ShapeError(f"{where}: more than one boss camp")
        if bosses:
            diff = need(a, "difficulty", where, str)
            rank = (DIFFICULTIES.index(diff), list(zones).index(aid) if aid in zones else len(zones))
            crate_ids = list(dict.fromkeys(c["crate"]["id"] for c in area_camps if (c.get("crate") or {}).get("id")))
            areas.append((rank, aid, a, diff, bosses[0], crate_ids))
    areas.sort(key=lambda x: x[0])

    zone_rows, zone_keys, boss_items, trophies, boss_mobs = [], [], {}, [], set()
    for _, aid, a, diff, boss, crate_ids in areas:
        if boss not in mobs:
            raise ShapeError(f"areas/{aid}.yml: boss {boss} has no mobs.yml entry")
        boss_mobs.add(boss)
        found = list(entries(boss))
        items = [str(e["item"]) for e in found if "item" in e]
        zone = [i.split(":", 1)[1] for i in items if i.split(":", 1)[-1] in zone_items]
        if len(set(zone)) != 1:
            raise ShapeError(f"{boss}: drops {len(set(zone))} zone items, not one")
        zone_keys.append(zone[0])
        sets = dict.fromkeys(filter(None, (set_of(c) for e in found for c in e.get("commands") or [])))
        specials = list(dict.fromkeys(i[8:] for i in items if i.startswith("special:")))
        for sid in specials:
            if sid.startswith("head_"):
                trophies.append(Row([special(sid), display(boss)], TROPHY_ICON))
            else:
                boss_items.setdefault(sid, []).append(display(boss))
        keys = [need(d["keys"], need(crates.get(c) or {}, "key", f"crates/{c}.yml", str), "keys.yml", dict) for c in crate_ids]
        zone_rows.append(Row([f"{clean(need(a, 'name', f'areas/{aid}.yml', str))} ({name(diff)})", display(boss),
                              d["names"].get(zone[0], name(zone[0])), ", ".join(sets) or "None",
                              ", ".join(f"{crate_label(c)} ({clean(need(k, 'display', 'keys.yml', str))})"
                                        for c, k in zip(crate_ids, keys)) or "None",
                              ", ".join(map(special, specials)) or "None"], d["icons"].get(zone[0])))

    item_rows = []
    for sid, by in boss_items.items():
        mat, title, lore = d["kinds"][sid]
        cd = f" {duration(int(cooldowns[sid]))} cooldown." if sid in cooldowns else ""
        item_rows.append(Row([title, f"{lore}{cd} Dungeon only.", ", ".join(by)], icon(mat)))

    # Where each material drops: regular mobs, bosses, the area crates, contracts.
    where = {}
    crate_order = list(dict.fromkeys(c for *_, ids in areas for c in ids))
    sources = [(m, "Bosses" if m in boss_mobs else "Regular mobs", list(entries(m))) for m in mobs]
    for c in crate_order:
        tid = need(crates[c], "loot", f"crates/{c}.yml", str)
        sources.append((c, crate_label(c), need(tables.get(tid) or {}, "entries", f"loot.yml:tables.{tid}", list)))
    for _, label, found in sources:
        for e in found:
            key = "spawner" if "spawner" in e else str(e.get("item", "")).removeprefix("itemsadder:")
            if key and not key.startswith(("minecraft:", "special:")):
                where.setdefault(key, []).append(label)
    for z in zones.values():
        where.setdefault(need(z, "item", "config.yml:contracts.zones", str), []).append("Contracts")
    all_crates = {crate_label(c) for c in crate_order}

    def where_text(key):
        labels = list(dict.fromkeys(where[key]))
        if len(all_crates) > 1 and all_crates <= set(labels):
            i = next(n for n, x in enumerate(labels) if x in all_crates)
            labels = labels[:i] + ["Every camp crate"] + [x for x in labels[i:] if x not in all_crates]
        return ", ".join(labels)

    ia = sorted((k for k in where if ":" in k and not k.startswith("cc:") and k not in zone_items), key=lambda k: d["names"].get(k, k))
    mat_rows = []
    for key in ia + zone_keys + sorted(k for k in where if k.startswith("cc:")) + (["spawner"] if "spawner" in where else []):
        if key == "spawner":
            label, pic = "Spawners", "spawner"
        elif key.startswith("cc:"):
            it = need(d["cc_items"], key[3:], "ChromaticCrafting/items.yml:items", dict)
            label, pic = clean(need(it, "name", f"items.yml:items.{key[3:]}", str)), icon(it.get("material"))
        else:
            label, pic = d["names"].get(key, name(key)), d["icons"].get(key)
        mat_rows.append(Row([label, where_text(key), ", ".join(uses.get(key, [])) or "Place it to farm its mob"], pic))
    return {"dungeon-zone-drops": zone_rows, "dungeon-boss-items": item_rows, "dungeon-trophies": trophies,
            "dungeon-materials": mat_rows}


def dungeon_tables(smp, dun, ctx):
    cd, cache = "plugins/ChromaticDungeons", {}
    java = "src/dev/zsciallo/chromaticdungeons/item/special/SpecialItems.java"

    def drops():
        if not cache:
            smp.need_jar("ChromaticDungeons", "MythicMobs")
            mythic = {m: clean(v["Display"]) for f in smp.folder("plugins/MythicMobs/packs/Heartwood/Mobs").values()
                      for m, v in f.items() if isinstance(v, dict) and v.get("Display")}
            cache.update(build_hw_drops({
                "mobs": smp.yaml(f"{cd}/mobs.yml"), "loot": smp.yaml(f"{cd}/loot.yml"), "areas": smp.folder(f"{cd}/areas"),
                "camps": smp.folder(f"{cd}/camps"), "crates": smp.folder(f"{cd}/crates"), "keys": smp.yaml(f"{cd}/keys.yml"),
                "config": smp.yaml(f"{cd}/config.yml"), "mythic": mythic, "names": ctx()["names"], "icons": ctx()["ia_icons"],
                "cc_items": need(smp.yaml("plugins/ChromaticCrafting/items.yml"), "items", "ChromaticCrafting/items.yml", dict),
                "recipes": {f: smp.yaml(f"plugins/ChromaticCrafting/recipes/{f}.yml") for f in ("zone_sets", "gear", "spawners")},
                "hw": ctx()["hw"], "kinds": special_kinds(dun.text(java))}))
        return cache

    loot = f"{cd}/loot.yml"
    for tid, title, repo, source, cols in (
            ("dungeon-zone-drops", "Drops by area", smp, loot,
             ["Area", "Mini boss", "Zone item", "Armour set", "Crate and key", "Boss items"]),
            ("dungeon-boss-items", "Boss items", dun, java, ["Item", "What it does", "Dropped by"]),
            ("dungeon-trophies", "Trophies", dun, java, ["Trophy", "Boss"]),
            ("dungeon-materials", "Materials", smp, loot, ["Material", "Drops from", "Used for"])):
        yield tid, title, repo, source, (), lambda tid=tid, cols=cols: (cols, drops()[tid], 0)


def guard(t, terms):
    """The first deny-list hit in a table as a message, else None. Gear tables may show a lore's 'N% chance'."""
    if t["id"].startswith("gear-"):
        terms = [p for p in terms if p.pattern != GEAR_CHANCE_TERM]
    for row in t["rows"]:
        for cell in row:
            hit = next((p.pattern for p in terms if p.search(cell)), None) or (KEY_GUARD.search(cell) and "key guard")
            if hit:
                return f"table {t['id']} cell {cell!r} matches {hit}"
    return None


def with_icons(t):
    """Add "icons" (one per row, a material or None) when at least one row has one."""
    icons = [getattr(r, "icon", None) for r in t["rows"]]
    if any(icons):
        t["icons"] = icons
    return t


def run(smp_ref, kit_ref, out_dir, dun_ref=REFS["dungeons"]):
    deny = json.loads(DENY.read_text(encoding="utf-8")) if DENY.exists() else {}
    terms = [re.compile(t, re.I) for t in deny.get("terms", SPEC_TERMS)]
    paths = deny.get("paths", SPEC_PATHS)
    smp, kit = Repo(SMP_REPO, smp_ref, paths), Repo(KIT_REPO, kit_ref, paths)
    dun = Repo(DUNGEONS_REPO, dun_ref, paths)
    names = {id(smp): "mc-server", id(kit): "mc-kit", id(dun): "chromatic-dungeons"}
    out, skipped, removed, notes = [], [], {}, []
    for tid, title, repo, source, jars, thunk in tables(smp, kit, dun):
        repo.need_jar(*jars)
        try:
            res = thunk()
        except FileNotFoundError as e:
            skipped.append(f"{tid} ({names[id(repo)]}:{e} not at {repo.sha})")
            continue
        base = {"source": f"{names[id(repo)]}:{source}", "ref": repo.sha}
        if tid == "enchants":
            gears, removed[tid], left_out = res
            notes.append(f"enchants: {sum(map(len, gears.values()))} in {len(gears)} gear groups, "
                         f"Shard items left out: {len(left_out)}")
            out += [with_icons({"id": f"enchants-{g}", "title": GEAR_TITLES[g], **base, "columns": ENCHANT_COLUMNS,
                                "rows": r}) for g, r in sorted(gears.items())]
            continue
        cols, rows, removed[tid] = res
        if not rows:
            raise ShapeError(f"{tid}: no rows from {source}")
        if tid.startswith("gear-"):
            for r in rows:  # site rule: no typed dashes in visitor text; lore's " -- " reads as a comma
                r[:] = [GEAR_DASH.sub(", ", c) for c in r]
        out.append(with_icons({"id": tid, "title": title, **base, "columns": cols, "rows": rows}))
    # A hit blocks its table (never written, old copy removed) and fails the run; the clean tables are still written.
    blocked = [msg for msg in (guard(t, terms) for t in out) if msg]
    out = [t for t in out if not guard(t, terms)]
    # Every table is written beside its file as .tmp and replaced straight over it; each previous table is first COPIED
    # to .bak (the live file is never moved, so a hard kill can leave extra files but never a missing table). On any
    # failure every table touched is put back from its copy (or removed if it is new), each restore on its own, and a
    # copy whose restore failed stays on disk.
    out_dir.mkdir(parents=True, exist_ok=True)
    written = {t["id"] for t in out}
    keep = written | {s.split()[0] for s in skipped}
    targets = [out_dir / f"{t['id']}.json" for t in out]
    stale = [p for p in out_dir.glob("*.json") if p.is_file() and p.stem not in keep]
    previous = [p for p in targets + stale if p.is_file()]
    done = []
    try:
        for t, p in zip(out, targets):
            p.with_name(p.name + ".tmp").write_text(json.dumps(t, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        for p in previous:
            shutil.copy2(p, p.with_name(p.name + ".bak"))
        for p in targets:
            done.append(p)  # before the replace: an interrupt right after it must still undo it
            os.replace(p.with_name(p.name + ".tmp"), p)
        for p in stale:
            done.append(p)
            p.unlink()
    except BaseException:  # KeyboardInterrupt too
        lost = []
        for p in done:
            try:
                if p in previous:
                    os.replace(p.with_name(p.name + ".bak"), p)
                else:
                    p.unlink(missing_ok=True)
            except OSError:  # its .bak stays on disk; the other restores still run
                lost.append(p.stem)
        # the .tmp files, and the copies no restore needs (their table was never touched), go
        for f in [p.with_name(p.name + ".tmp") for p in targets] + [p.with_name(p.name + ".bak") for p in previous
                                                                    if p.stem not in lost]:
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass
        if lost:
            raise NotRestored(", ".join(lost)) from None
        raise
    for p in [*out_dir.glob("*.json.tmp"), *out_dir.glob("*.json.bak")]:
        p.unlink()
    return out, skipped, removed, notes, blocked


class NotRestored(OSError):
    """A failed write phase could not put these tables back (their previous copy is left as .json.bak)."""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--smp-ref", default=REFS["smp"])
    ap.add_argument("--kit-ref", default=REFS["kit"])
    ap.add_argument("--dun-ref", default=REFS["dungeons"])
    ap.add_argument("--out", type=pathlib.Path, default=OUT)
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        out, skipped, removed, notes, blocked = run(a.smp_ref, a.kit_ref, a.out, a.dun_ref)
    except ShapeError as e:
        print(f"facts.py: {e}", file=sys.stderr)
        return 1
    except NotRestored as e:
        print(f"facts.py: writing {a.out} failed and {e} could not be put back (the previous copy is left as .json.bak)",
              file=sys.stderr)
        return 1
    except (OSError, KeyboardInterrupt) as e:
        print(f"facts.py: writing {a.out} failed, the previous files are kept ({e or 'interrupted'})", file=sys.stderr)
        return 1
    for t in out:
        print(f"{t['id']}: {len(t['rows'])} rows ({t['source']} @ {t['ref']})")
    print("\n".join(notes))
    print("chance numbers removed: " + (", ".join(f"{k} {v}" for k, v in removed.items() if v) or "none"))
    for s in skipped:
        print(f"SKIPPED: {s}")
    for b in blocked:
        print(f"BLOCKED by the deny-list guard, not written: {b}", file=sys.stderr)
    return 1 if blocked else 0


if __name__ == "__main__":
    sys.exit(main())
