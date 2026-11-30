"""SMP crates from ChromaticLoot crates.yml (run 20261129-smp-crates K7): python -B test/wiki_crates_test.py

When plugins/ChromaticLoot/crates.yml exists at the mc-server ref, smp-crates, smp-kits / battlepass key names and the
gear tables come from it alone; otherwise the ExcellentCrates reading stays. The source choice lives in tables(), so the
fixture checks build real tables from a throwaway git repo read through facts.Repo. Then the real data: origin/main
(ExcellentCrates) against the run branch (crates.yml), every difference written to K7-real-diff.md.
Kept out of tools/wiki/test_facts.py only because that path is not a test path for the test writer; the fixtures mirror
its own.
"""
import contextlib
import copy
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools" / "wiki"))
import facts  # noqa: E402

SCRATCH = tempfile.TemporaryDirectory(prefix="k7-", ignore_cleanup_errors=True)


LOOT_FILE = "plugins/ChromaticLoot/crates.yml"
LISTING_PATH = "plugins/ChromaticLoot/listing.json"
GEAR_FACTS = {}  # (crate, entry) -> {grant index: listing fields}: hand-written item facts of a fixture (set below)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def item_record(item_id, count, **extra):
    """One item record as ChromaticLoot's listing writes it (K6d), for a stack of id x count with nothing else on it."""
    return {"count": count, "custom_name": False, "enchantments": {}, "glint": False, "hidden": [], "id": item_id,
            "item_model": None, "lore": [], "model_data": None,
            "name": " ".join(w.capitalize() for w in str(item_id).removeprefix("minecraft:").split("_")), "obfuscated": False,
            "spawner_mobs": [] if item_id == "minecraft:spawner" else None, "stored_enchantments": {}, "tooltip_hidden": False,
            "trim": None, **extra}


def plain_name(text):
    # Amendment 9e.3: no strip; the exporter writes the game's text as is, so a blank name stays blank and the tool must refuse it.
    return re.sub(r"<[^<>]*>", "", text) if isinstance(text, str) else ""


def grant_record(g):
    # shortcut: id / count are the first id:"..." and count:N of the item: string; the kept fixtures have no components.
    if not (isinstance(g, str) and g.startswith("item:")):
        return {"kind": "command"}
    found_id, found_count = re.search(r'id:"([^"]*)"', g), re.search(r"count:(\d+)", g)
    return {"kind": "item", **item_record(found_id.group(1) if found_id else "minecraft:air", int(found_count.group(1)) if found_count else 1)}


def listing_for(data):
    """Amendment 9a ruling 4: a test-local listing.json for fixture crates.yml bytes. Plain YAML, every scalar as text;
    only the top-level id and count of an item: string; never a weight; crates_sha256 of the bytes themselves."""
    try:
        doc = facts.yaml.load(data.decode("utf-8"), Loader=facts.yaml.BaseLoader)
    except Exception:  # noqa: BLE001 - unreadable YAML: the wiki's own YAML refusal is the one under test
        doc = None
    as_map = lambda v: v if isinstance(v, dict) else {}  # noqa: E731
    as_list = lambda v: v if isinstance(v, list) else []  # noqa: E731
    doc = as_map(doc)
    currencies, placed = as_map(doc.get("currencies")), {as_map(b).get("crate") for b in as_list(doc.get("blocks"))}
    crates = []
    for cid, c in as_map(doc.get("crates")).items():
        c = as_map(c)
        cur, rewards = as_map(currencies.get(c.get("currency"))), []
        for e in as_list(c.get("pool")):
            e = as_map(e)
            if "pick" in e:
                grants = [{"kind": "pick", "options": [[grant_record(g) for g in as_list(as_map(o).get("grants"))] for o in as_list(e["pick"])]}]
            else:
                grants = [grant_record(g) for g in as_list(e.get("grants", [e["reward"]] if "reward" in e else []))]
            for i, extra in GEAR_FACTS.get((cid, e.get("id")), {}).items():
                grants[i].update(extra)
            shown = e.get("display")
            display = None
            if isinstance(shown, str):
                found = re.search(r'id:"([^"]*)"', shown)
                display = item_record(found.group(1) if found else "minecraft:air", 1, name=plain_name(e.get("name")))
            rewards.append({"display": display, "grants": grants, "id": e.get("id"), "name": plain_name(e.get("name")), "obfuscated": False})
        crates.append({"block": cid in placed, "currency": {"id": c.get("currency"), "key": cur.get("provider") == "key",
                                                            "name": plain_name(cur.get("name"))},
                       "id": cid, "name": plain_name(c.get("name")), "rewards": rewards})
    return json.dumps({"crates": crates, "crates_sha256": sha256(data), "minecraft": "26.2", "schema": 1}, indent=2) + "\n"


def body_bytes(path, body):
    if isinstance(body, bytes):
        return body
    if isinstance(body, str):
        return body.encode("utf-8")
    if path.endswith(".json"):
        return json.dumps(body).encode("utf-8")
    return facts.yaml.safe_dump(body, allow_unicode=True, sort_keys=False).encode("utf-8")


def git_repo(files):
    """A git repo holding files (path -> text, bytes, or a dict written as YAML), read like mc-server at HEAD. A crates.yml
    without a listing.json gets the test-local listing (Amendment 9a ruling 4); a listing.json of None is left out."""
    d = tempfile.mkdtemp(dir=SCRATCH.name)
    files = dict(files)
    if LOOT_FILE in files and LISTING_PATH not in files:
        files[LISTING_PATH] = listing_for(body_bytes(LOOT_FILE, files[LOOT_FILE]))
    for path, body in files.items():
        if body is None:
            continue
        p = pathlib.Path(d, path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body_bytes(path, body))  # bytes as given: the listing hashes them
    for args in (["init", "-q"], ["-c", "core.autocrlf=false", "add", "-A"],
                 ["-c", "user.name=k7", "-c", "user.email=k7@test", "commit", "-qm", "fixture"]):
        subprocess.run(["git", "-C", d, *args], check=True, capture_output=True)
    return facts.Repo(d, "HEAD", [])


def ec(loot, listing=None):
    """facts.ec_from_loot with the listing of the same file (the test-local one unless given), Amendment 9."""
    if listing is None:
        listing = json.loads(listing_for(facts.yaml.safe_dump(loot, allow_unicode=True, sort_keys=False).encode("utf-8")))
    return facts.ec_from_loot(loot, listing)


LOOT_TABLES = ("smp-crates", "smp-kits", "battlepass-free", "gear-chromatic", "gear-corrupted", "gear-voter")


def built(repo):
    """{table id: (source, rows)} for LOOT_TABLES, and everything the build printed."""
    log, res = io.StringIO(), {}
    with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        for tid, _, _, source, _, thunk in facts.tables(repo, repo, repo):
            if tid in LOOT_TABLES:
                res[tid] = (source, thunk()[1])
    return res, log.getvalue()


# As in tools/wiki/test_facts.py.
HW_SRC = '''SETS = {"Mossy": ("Mossgate Landing", "EASY", "5B7F3A", "wild", "emerald", "7FBF5A", "Bonus.", {
    "helmet": ("Mossy Cap", {}, [("glowing", 1)], "Spores settle.")})}
HEARTGROWN_SETS = ("Mossy",)
TIER_ENCHANTS = {"EASY": (2, 2)}
HEARTGROWN_ENCHANTS = (4, 3)
AE_ENCHANTS = {"glowing": ("Glowing", "AAAAAA")}
BRANCH_ID = "branch_of_heartwood"
BRANCH_NAME = "Branch of Heartwood"
BRANCH_ENCHANTS = {"sharpness": 5}
BRANCH_AE = []
BRANCH_LORE = [[("555555", "It still remembers growing.")]]
'''
BLADE = ('{components:{"minecraft:custom_name":{text:"Corrupted Blade"},"minecraft:enchantments":{"minecraft:sharpness":5,'
         '"minecraft:looting":3}},count:1,id:"minecraft:netherite_sword"}')


def crate(label, key, rewards):
    return {"display": {"name": label}, "blocks": {"positions": {"spawn": ["1,2,3,0.0,0.0"]}},
            "key_requirements": {"enabled": True, "keys": {key: {"amount": 1}}},
            "rewards": {"required_rewards": 1, "reward_list": {r: {"reward_id": r} for r in rewards}}}


BASE_FILES = {
    "plugins/AdvancedEnchantments/armorSets/Chromatic.yml": {"material": "NETHERITE", "items": {
        "helmet": {"name": "Chromatic Helmet", "enchants": ["protection:5"], "lore": []},
        "boots": {"name": "Chromatic Boots", "enchants": ["protection:4"], "lore": []}}},
    "plugins/AdvancedEnchantments/armorSets/ChromaticSword.yml": {"material": "NETHERITE_SWORD", "items": {
        "weapon": {"name": "Chromatic Sword", "enchants": ["sharpness:8"], "lore": []}}},
    "plugins/AdvancedEnchantments/enchantments.yml": {},
    **{f"plugins/ItemsAdder/contents/{ns}/configs/{ns}.yml": {"items": {}}
       for ns in ("chromatic", "living_prism", "halloween", "shards", "clusters")},
    **{f"plugins/ChromaticCrafting/recipes/{f}.yml": {"recipes": {}} for f in ("gear", "zone_sets", "shards", "clusters", "apex")},
    "plugins/ChromaticDungeons/loot.yml": {"tables": {}},
    "tools/hw_gear.py": HW_SRC,
    "plugins/Essentials/kits.yml": {"kits": {"vipplus": {"delay": 86400, "items": ["/cratekey give {USERNAME} test_key 2"]}}},
    "plugins/BattlePass/rewards.yml": {"1": {"name": "2x Test Key", "commands": ["cratekey give %player% test_key 2"]}},
    "plugins/BattlePass/passes/free.yml": {"tiers": {"1": {"rewards": ["1"]}}},
}
EC = "plugins/ExcellentCrates/objects"
BOOTS = {"base": {"weight": 1}, "preview": {"name": "Boots"},
         "commands": {"bundles": {"0": {"commands": ["asets givepiece %player_name% Chromatic BOOTS"], "weight": 1}}}}
OLD_FILES = {  # the ExcellentCrates 7 layout, deliberately different from the new file
    f"{EC}/key/test_key.yml": {"display": {"name": "Old Test Key"}},
    f"{EC}/crate/chroma_crate.yml": crate("Old Chroma Crate", "test_key", ["boots", "oldblade"]),
    f"{EC}/crate/old_crate.yml": crate("Old Crate", "test_key", ["boots"]),
    f"{EC}/reward/chroma_crate/boots.yml": BOOTS,
    f"{EC}/reward/chroma_crate/oldblade.yml": {"preview": {"name": "Old Blade"},
                                              "items": {"item_list": {"0": {"Data": {"Value": BLADE.replace("Corrupted", "Old")}}}}},
    f"{EC}/reward/old_crate/boots.yml": BOOTS,
}


def entry(eid, label, *grants, **extra):
    return {"id": eid, "name": label, "icon": "minecraft:stone", "rarity": "COMMON", "weight": 1,
            **({"grants": list(grants)} if grants else {}), **extra}


VOTER = ('{components:{"minecraft:custom_name":{text:"Voter Helm"},"minecraft:enchantments":{"minecraft:protection":4}},'
         'count:1,id:"minecraft:iron_helmet"}')
LOOT_PATH = "plugins/ChromaticLoot/crates.yml"
LOOT_YML = {
    "currencies": {"test_key": {"provider": "key", "name": "<white>Test Key</white>"},
                   "vote_key": {"provider": "key", "name": "Vote Key"},
                   # Scope change (Amendment 8 point 2): one key per crate; hidden_crate had shared test_key.
                   "hidden_key": {"provider": "key", "name": "Hidden Key"}},
    "rarities": ["COMMON"],
    "crates": {
        "chroma_crate": {"name": "<gradient:#F2CCFF:#7B2FBE><b>Chroma Crate</b></gradient>", "currency": "test_key",
                         "price": 1, "open_event": True, "pool": [
            entry("sword", "<b>Chromatic Sword</b>",
                  "command:asets givepiece %player% ChromaticSword WEAPON", "command:ae giveitem %player% stattrak 1"),
            entry("blade", "Corrupted Blade", "item:" + BLADE),
            entry("ingot", "Netherite Ingot", 'item:{count:2,id:"minecraft:netherite_ingot"}'),
            entry("rib", "Trim Rib", 'item:{count:1,id:"minecraft:rib_armor_trim_smithing_template"}'),
            entry("spawner", "<#55FFFF>Mob Spawner", pick=[{"weight": 1, "grants": ["command:ss give %player% ZOMBIE 1",
                                                                                  "command:asets givepiece %player% Chromatic BOOTS"]},
                                                         {"weight": 1, "grants": ['item:{count:5,id:"minecraft:diamond"}']}])]},
        "vote_crate": {"name": "Vote Crate", "currency": "vote_key", "price": 1, "open_event": False,
                       "pool": [entry("helm", "Voter Helm", "item:" + VOTER)]},
        "hidden_crate": {"name": "Hidden Crate", "currency": "hidden_key", "price": 1, "open_event": False,  # no blocks row
                         "pool": [entry("helmet", "Chromatic Helmet", "command:asets givepiece %player% Chromatic HELMET")]}},
    "blocks": [{"world": "spawn", "x": 1, "y": 2, "z": 3, "crate": "chroma_crate"},
               {"world": "spawn", "x": 4, "y": 2, "z": 3, "crate": "vote_crate"}],
}
# Amendment 9: what the game says the BLADE and VOTER grants are, as listing.json carries it (the item: strings above are
# no longer read; their SNBT stays only as fixture text).
GEAR_FACTS.update({("chroma_crate", "blade"): {0: {"name": "Corrupted Blade", "custom_name": True, "glint": True,
                                                   "enchantments": {"minecraft:sharpness": 5, "minecraft:looting": 3}}},
                   ("vote_crate", "helm"): {0: {"name": "Voter Helm", "custom_name": True, "glint": True,
                                                "enchantments": {"minecraft:protection": 4}}}})
EXPECTED = {
    "smp-crates": [["Chroma Crate", "Test Key",
                    "Chromatic Sword, Corrupted Blade, Netherite Ingot x2, Mob Spawner, Armour trims (Rib)"],
                   ["Vote Crate", "Vote Key", "Voter Helm"]],  # Hidden Crate has no blocks row; the pick is one name
    "smp-kits": [["VIP+", "/kit vipplus", "1 d", "Test Key x2"]],
    "battlepass-free": [["1", "2x Test Key"]],
    "gear-chromatic": [["Chromatic Helmet", "Protection V", "None", "No longer obtainable"],  # only the unplaced crate
                       ["Chromatic Sword", "Sharpness VIII", "None", "Chroma Crate"]],  # boots: old files, or a pick bundle (not Obtained)
    "gear-corrupted": [["Corrupted Blade", "Sharpness V, Looting III", "Chroma Crate"]],
    "gear-voter": [["Voter Helm", "Protection IV", "Vote Crate"]],
}

# The old fixture is valid: without the new file, the old layout lists Old Crate and its boots.
old_only, _ = built(git_repo({**BASE_FILES, **OLD_FILES}))
assert ["Old Crate", "Old Test Key", "Boots"] in old_only["smp-crates"][1], old_only["smp-crates"]
assert any(r[0] == "Chromatic Boots" for r in old_only["gear-chromatic"][1]), old_only["gear-chromatic"]

# AC3, AB1, AB2 on the new file; AB3 (both layouts: the new file wins entirely) and AB4 (old-only crate not listed, logged).
for label, files in (("new file only", {**BASE_FILES, LOOT_PATH: LOOT_YML}),
                     ("both layouts", {**BASE_FILES, **OLD_FILES, LOOT_PATH: LOOT_YML})):
    res, log = built(git_repo(files))
    got = {tid: rows for tid, (_, rows) in res.items()}
    assert got == EXPECTED, (label, got)
    assert res["smp-crates"][0] == LOOT_PATH, (label, res["smp-crates"][0])
    assert [r.icon for r in got["gear-corrupted"] + got["gear-voter"]] == ["netherite_sword", "iron_helmet"], label
    cells = json.dumps(got)
    assert not any(c in cells for c in ("<", ">", "Diamond", "Zombie", "Old ")), (label, cells)
    # Weights of 1 are committed; distinctive weights are put in here, in memory (Amendment 6 point 9).
    weighted = json.loads(json.dumps(files[LOOT_PATH]).replace('"weight": 1,', '"weight": 4421,').replace('"weight": 1}', '"weight": 4421}'))
    assert "4421" in json.dumps(weighted)
    assert "4421" not in json.dumps({t: r for t, (_, r) in built(git_repo({**files, LOOT_PATH: weighted}))[0].items()}), label
    if label == "both layouts":
        assert "old_crate" in log, f"no log line names the old-only crate old_crate: {log!r}"

# An unknown shape is an error naming the crate and the entry.
for bad, words in ((lambda d: d["crates"]["chroma_crate"]["pool"][0]["grants"].__setitem__(0, "money:5"), ("chroma_crate", "sword")),
                   (lambda d: d["crates"]["vote_crate"].__setitem__("currency", "lost_key"), ("vote_crate", "lost_key"))):
    broken = json.loads(json.dumps(LOOT_YML))
    bad(broken)
    try:
        built(git_repo({**BASE_FILES, LOOT_PATH: broken}))
    except facts.ShapeError as e:
        assert all(w in str(e) for w in words), (words, str(e))
    else:
        raise AssertionError(f"no ShapeError naming {words}")
# Scope change (Amendment 9 point 1): the Amendment 2 / AB5 display checks (DISPLAY_YML: names, counts and markup,
# hover / click events and 5000 characters read from display SNBT; a nameless entry without display refused) went: the
# wiki reads no SNBT. New protection: the Amendment 9 checks at the end (clean pair, empty listing name, markup in
# listing text, no SNBT). The YAML half stays: markup in crates.yml names.
# Amendment 6 point 3 (scope change): markup outside the real file's tag forms is refused, no longer stripped.
for where, edit in (("chroma_crate", lambda d: d["crates"]["chroma_crate"].__setitem__("name", "Chroma Crate<script></script>")),
                    ("sword", lambda d: d["crates"]["chroma_crate"]["pool"][0].__setitem__("name", "<b>Chromatic Sword</b> <script>alert(1)</script>")),
                    ("test_key", lambda d: d["currencies"]["test_key"].__setitem__("name", "<gold>Test Key</gold>"))):
    broken = json.loads(json.dumps(LOOT_YML))
    edit(broken)
    try:
        built(git_repo({**BASE_FILES, LOOT_PATH: broken}))
    except facts.ShapeError as e:
        assert where in str(e), (where, str(e))
    else:
        raise AssertionError(f"markup outside the grammar accepted: {where}")
# ---- Amendment 3 (reviewer r1 + breaker r1)
# Test-local and independent of facts.py (point 7): tags off by repeated passes, legacy codes off, small caps folded,
# case and spaces folded; "Smithing Template" folded off (the store drops it, the wiki keeps it).
SMALL_LOCAL = dict(zip("ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡʏᴢ", "abcdefghijklmnopqrstuvwyz"))


def fold(text):
    t, prev = str(text or ""), None
    while prev != t:
        prev, t = t, re.sub(r"<[^<>]*>", "", t)
    t = re.sub(r"[&§](#[0-9a-f]{6}|[0-9a-fk-or])", "", t, flags=re.I)
    t = "".join(SMALL_LOCAL.get(c, c) for c in t)
    return re.sub(r" smithing template$", "", " ".join(t.split()).lower())


def wiki_names(loot, listing=None):
    """{crate: {entry: shown name}} as the wiki states it, every entry, placed or not."""
    _, rewards, _ = ec(loot, listing)
    return {cid: {eid: facts.reward_name(r, f"{cid}/{eid}") for eid, r in rs.items()} for cid, rs in rewards.items()}


def one(pool):
    return {"currencies": {"k": {"provider": "key", "name": "Kay"}},
            "crates": {"c1": {"name": "C One", "currency": "k", "price": 1, "pool": pool}},
            "blocks": [{"world": "w", "x": 1, "y": 2, "z": 3, "crate": "c1"}]}


# Scope change (Amendment 9 point 1): point 3 (a nameless entry's name from the display SNBT, one fixture per shape)
# went; the name is the listing's (Amendment 9 checks below).

# Point 8: the name is bounded after the " xN" count is appended.
long_row = facts.build_smp_crates(*ec(one([{"id": "a", "name": "y" * 300, "icon": "minecraft:stone",
                                                             "rarity": "COMMON", "weight": 1,
                                                             "grants": ['item:{count:5,id:"minecraft:stone"}']}])))
assert len(long_row[0][2]) <= 256 and long_row[0][2].startswith("yyy"), len(long_row[0][2])
# ---- Amendment 4 (reviewer r2 + breaker r2): read as the game reads it, or a ShapeError naming crate and entry.
def odd(**fields):
    return one([{"id": "odd_entry", "icon": "minecraft:stone", "rarity": "COMMON", "weight": 1,
                 "grants": ["command:eco give %player% 1"]} | fields])


def refused(loot, why, at=("c1", "odd_entry")):
    try:  # the table and every entry name: the two places a crates.yml entry reaches the wiki
        facts.build_smp_crates(*ec(loot))
        wiki_names(loot)
    except facts.ShapeError as e:  # a RecursionError or any other error is not a refusal (L2)
        assert all(w in str(e) for w in at), (why, str(e))
    else:
        raise AssertionError(f"no ShapeError for {why}")


# Scope change (Amendment 9 point 1): point 3 (the quantity is the top-level count in the grant SNBT, never a nested
# one) went; the quantity is the listing's count (Amendment 9 checks below).
# Point 4: limit.global is an integer of at least 1.
for g in ("5", 1.5, True, 0, -1):
    refused(odd(name="Big Prize", limit={"global": g}), f"limit.global {g!r}")
assert wiki_names(odd(name="Big Prize", limit={"global": 3}))["c1"]["odd_entry"] == "Big Prize"
# Scope change (Amendment 9 point 1): point 5 (escapes, unprefixed ids, non-text components, unreadable or too deep
# display SNBT) went with the SNBT readers.
# Point 6: an entry name in small caps is folded like a display name.
assert wiki_names(odd(name="ᴢᴏᴍʙɪᴇ ꜱᴘᴀᴡɴᴇʀ"))["c1"]["odd_entry"] == "Zombie Spawner"
# ---- Amendment 5 (reviewer r3 + breaker r3): a strict subset by allow-lists, one fixture per boundary.
def odd_crate(entry=None, **crate):
    loot = odd(**(entry or {"name": "Box"}))
    loot["crates"]["c1"].update(crate)
    return loot


def steps(openings, **more):
    return {"milestones": {**more, "steps": [{"openings": openings, "reward": "odd_entry"}]}}


def yaml_text(entry="", crate=""):
    """crates.yml as text, read by the wiki's own YAML loader (the game reads YAML 1.1)."""
    return ("currencies:\n  k: {provider: key, name: Kay}\n  test_key: {provider: key, name: Test Key}\nrarities: [COMMON]\n"
            "crates:\n  c1:\n    name: C One\n    currency: k\n    price: 1\n" + crate +
            "    pool:\n    - id: odd_entry\n      name: Box\n      icon: minecraft:stone\n      rarity: COMMON\n      weight: 1\n"
            "      grants: ['command:eco give %player% 1']\n" + entry +
            "blocks:\n- {world: w, x: 1, y: 2, z: 3, crate: c1}\n")


def text_rows(text):
    return built(git_repo({**BASE_FILES, LOOT_PATH: text}))[0]["smp-crates"][1]


def text_refused(text, why, at=("c1", "odd_entry")):
    try:
        text_rows(text)
    except facts.ShapeError as e:
        assert all(w in str(e) for w in at), (why, str(e))
    else:
        raise AssertionError(f"no ShapeError for {why}")


# Point 1: YAML 1.1 as the game (010 is 8, 0o10 is a string, no/off are booleans); merge read as the game or refused.
text_refused(yaml_text("      limit: {global: 010}\n"), "limit.global 010 (Amendment 6 point 2; read as 8 in round 5)")
text_refused(yaml_text("      limit: {global: 0o10}\n"), "limit.global 0o10 (a string to the game)")
for word in ("no", "off"):  # the boolean SnakeYAML reads, or refused naming the crate (only true / false are pinned)
    try:
        rows = text_rows(yaml_text(crate=f"    milestones:\n      repeatable: {word}\n      steps:\n      - {{openings: 1, reward: odd_entry}}\n"))
    except facts.ShapeError as e:
        assert "c1" in str(e), (word, str(e))
    else:
        assert rows == [["C One", "Kay", "Box"]], word
try:
    text_rows(yaml_text("      limit: {<<: {global: 2}}\n"))
except facts.ShapeError as e:
    assert "c1" in str(e) and "odd_entry" in str(e), str(e)
# Point 1: price is the integer 1; limit.global and openings are integers in 1..2147483647; repeatable a boolean or
# absent; limit a mapping or absent.
assert wiki_names(odd_crate())["c1"]["odd_entry"] == "Box"
for price in (2, "1"):
    refused(odd_crate(price=price), f"price {price!r}", ("c1",))
assert wiki_names(odd(name="Box", limit={"global": 2147483647}))["c1"]["odd_entry"] == "Box"
refused(odd(name="Box", limit={"global": 2147483648}), "limit.global 2147483648")
for o in (1, 2147483647):
    assert wiki_names(odd_crate(**steps(o)))["c1"]["odd_entry"] == "Box", o
for o in (0, 2147483648, 1.5, "3"):
    refused(odd_crate(**steps(o)), f"openings {o!r}", ("c1",))
for r in ("yes", 1, None):
    refused(odd_crate(**steps(1, repeatable=r)), f"repeatable {r!r}", ("c1",))
for lim in (3, [1], "x"):
    refused(odd(name="Box", limit=lim), f"limit {lim!r}")  # breaker r3 L3: was an AttributeError
# Scope change (Amendment 9 point 1): point 2 (SNBT escapes, numbers, the grant count 1..99 in the item: SNBT) and
# the display half of point 3 (text component keys) went with the SNBT readers. The YAML half of point 3 stays.
for n in ("<red></red>", "<lang:item.minecraft.elytra>"):
    refused(odd(name=n), f"empty entry name {n}")
# Scope change (Amendment 9 point 1): point 4 (unprefixed component ids in a gear grant keep the row) went: the gear
# facts are the listing's (GEAR_FACTS above; Amendment 9 checks below).
# Point 6: the wiki reads the currency icon as the store does; the value matches ^(minecraft:)?[a-z0-9_]+$.
def with_icon(icon):
    loot = json.loads(json.dumps(LOOT_YML))
    loot["currencies"]["test_key"]["icon"] = icon
    return built(git_repo({**BASE_FILES, LOOT_PATH: loot}))[0]


art = with_icon("minecraft:trial_key")
assert {r[0]: r.icon for r in art["smp-crates"][1]}["Chroma Crate"] == "trial_key", art["smp-crates"][1]
assert [r.icon for r in art["smp-kits"][1]] == ["trial_key"], art["smp-kits"][1]  # the kit gives only that key
assert {r[0]: r.icon for r in with_icon("trial_key")["smp-crates"][1]}["Chroma Crate"] == "trial_key"
for bad in ("Trial_Key", "chromabit:crate_key", "", "minecraft:"):
    try:
        with_icon(bad)
    except facts.ShapeError as e:
        assert "test_key" in str(e), (bad, str(e))
    else:
        raise AssertionError(f"no ShapeError for currency icon {bad!r}")
# ---- Amendment 6: one boundary fixture per rule (breaker r4 cases plus a6_* files, weights of 1) and the shared corpus.
# The expectations are test/fixtures/k7-cases/expect.json, the same file the Tebex store test reads.
CASES = pathlib.Path(__file__).resolve().parent / "fixtures" / "k7-cases"
EXPECT6 = json.loads((CASES / "expect.json").read_text(encoding="utf-8"))
# Same constant as the Tebex real-crates test, so a one-sided edit of either copy fails.
assert hashlib.sha256((CASES / "expect.json").read_text(encoding="utf-8").encode("utf-8")).hexdigest() == \
    "57c82ae48d8aad7a648930685d509c6385e401a5190e83884081936f985c66b2", "expect.json differs from the Tebex copy"


def wiki_read(text):
    """What the wiki makes of a crates.yml text: the smp-crates rows, the crate / key ids and every entry's shown name."""
    repo = git_repo({**BASE_FILES, LOOT_PATH: text})
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        rows = next(thunk() for tid, _, _, _, _, thunk in facts.tables(repo, repo, repo) if tid == "smp-crates")[1]
    loot, listing = repo.yaml(LOOT_PATH), json.loads(repo.text(LISTING_PATH))
    crates, _, keys = ec(loot, listing)
    return {"rows": rows, "crates": sorted(str(c).removesuffix(".yml") for c in crates), "keys": sorted(map(str, keys)), "names": wiki_names(loot, listing)}


def judge6(read, x, label):
    """None when the outcome matches x, else the reason."""
    try:
        got = read()
    except facts.ShapeError as e:
        if x["verdict"] == "accept":
            return f"{label}: refused, expected accepted: {e}"
        missing = [f for f in x.get("at", []) if not re.search(rf"(?<![\w])(?:{f})(?![\w])", str(e))]
        if missing or (x.get("says") and x["says"] not in str(e)):
            return f"{label}: the refusal does not name {missing or x['says']}: {e}"
        return None
    except Exception as e:  # noqa: BLE001 - any other error reaching the top is a failure (point 7)
        return f"{label}: {type(e).__name__} reached the top: {e}"
    if x["verdict"] == "refuse":
        return f"{label}: accepted, expected a refusal naming {x.get('at')}"
    if "crates" in x and got["crates"] != x["crates"]:
        return f"{label}: crates {got['crates']}"
    if "keys" in x and got["keys"] != x["keys"]:
        return f"{label}: keys {got['keys']}"
    for cid, ids in (x.get("entries") or {}).items():
        if sorted(got["names"][cid]) != sorted(ids):
            return f"{label}: entries {list(got['names'][cid])}"
    if "name" in x:
        cid, eid, want = x["name"]
        shown = got["names"][cid][eid]
        if "qty" in x:  # Amendment 7 point 5: the quantity too (the wiki writes it as " xN" after the name)
            want = f"{want} x{x['qty']}" if x["qty"] > 1 else want
        else:
            shown = re.sub(r" x\d+$", "", shown)
        if shown != want:
            return f"{label}: shown name {shown!r}, expected {want!r}"
    return None


fails = [r for f, x in EXPECT6["cases"].items() if (r := judge6(lambda f=f: wiki_read((CASES / f).read_text(encoding="utf-8")), x, f))]
# Amendment 9g (scope change): y8 / y9 were "accepted, name shown" (they pass the text grammar); the owner's no-rates rule
# now guards the wiki's crate cells (9e.4), so the wiki refuses them naming crate and reward. The shared expect.json keeps
# the store's expectation (accepted at load, refused at its validate step).
WIKI_REFUSES = {"y8", "y9"}
assert WIKI_REFUSES <= {i["entry"]["id"] for i in EXPECT6["corpus"]}
for item in EXPECT6["corpus"]:
    entry6, want, qty = item["entry"], None if item["entry"]["id"] in WIKI_REFUSES else item["name"], item["qty"]
    loot6 = {"currencies": {"k1": {"provider": "key", "name": "Key One"}}, "rarities": ["COMMON"],
             "crates": {"c1": {"name": "Crate One", "currency": "k1", "price": 1, "pool": [entry6]}},
             "blocks": [{"world": "spawn", "x": 0, "y": 0, "z": 0, "crate": "c1"}]}
    x = {"verdict": "refuse", "at": ["c1", entry6["id"]]} if want is None else {"verdict": "accept", "name": ["c1", entry6["id"], want], "qty": qty}
    r = judge6(lambda: wiki_read(facts.yaml.safe_dump(loot6, allow_unicode=True, sort_keys=False)), x, entry6["id"])
    if r is None and want is not None:
        shown = wiki_read(facts.yaml.safe_dump(loot6, allow_unicode=True, sort_keys=False))["names"]["c1"][entry6["id"]]
        r = None if shown == (f"{want} x{qty}" if qty > 1 else want) else f"{entry6['id']}: {shown!r}, expected {want!r} x{qty}"
    if r:
        fails.append(r)
# Amendment 6 point 2a / Amendment 7 point 1: ids are text after the game-like typing, as values (entry id, step reward)
# and as map keys (crate, currency). The tokens hold no regex metacharacters, so they serve as `at` fragments as they are.
for where, tpl in EXPECT6["ids2a"]["templates"].items():
    for id6 in EXPECT6["ids2a"]["inside"] + EXPECT6["ids2a"]["outside"]:
        if id6 in EXPECT6["ids2a"]["outside"]:
            x = {"verdict": "refuse", "at": [id6] if where in ("crate", "currency") else ["c1"]}
        else:
            x = {"verdict": "accept", **({"crates": [id6]} if where == "crate" else {"keys": [id6]} if where == "currency"
                                         else {"entries": {"c1": [id6]}})}
        if r := judge6(lambda: wiki_read(tpl.replace("{ID}", id6)), x, f"2a {where} {id6}"):
            fails.append(r)
assert not fails, "\n".join(fails)
print("fixture checks: PASS")

# Real data, AC4 as amended. (b) REPORTED: the origin/main (ExcellentCrates) to run branch (crates.yml) difference goes
# to K7-real-diff.md for the owner. (a) ASSERTED: the run-branch tables state what crates.yml grants. Then AC5.
# The one place the run ref is set (K7 Amendment 2): until K6 merges, check with K7_SMP_REF=orch/20261129-smp-crates-K6.
OLD_REF, NEW_REF = facts.REFS["smp"], os.environ.get("K7_SMP_REF", "orch/20261129-smp-crates")
DIFF = pathlib.Path("F:/Work/minecraft/.orch/runs/20261129-smp-crates/K7-real-diff.md")
SECTION = "## Website facts (tools/wiki/facts.py)"


# ---- Amendment 9 (+ 9a rulings): every item fact from ChromaticLoot's listing.json, read from the same ref as crates.yml
# and refused when stale, foreign, or not the same rewards. The clean pair is test/fixtures/k7-listing/ (the same bytes as
# the Tebex copy; weights 1). Each check is run and every failure reported together.
PAIR = pathlib.Path(__file__).resolve().parent / "fixtures" / "k7-listing"
PAIR_YML = (PAIR / "crates.yml").read_bytes()
PAIR_LIST = json.loads((PAIR / "listing.json").read_text(encoding="utf-8"))
assert (sha256(PAIR_YML), sha256((PAIR / "listing.json").read_bytes())) == (
    "89d01f6b96b598e37c73881f38d3f9f31c7f871edf3ac0b9c69cf223d91b55c4",
    "fcf2b386dbbcb8d8da2be5fa6ecdaeb82650dda0dddc97cb86089eed9c93b531"), "the k7-listing pair differs from the Tebex copy"
assert PAIR_LIST["crates_sha256"] == sha256(PAIR_YML)
PAIR_TABLES = ("smp-crates", "gear-corrupted", "gear-voter")
PAIR_EXPECTED = {
    "smp-crates": [["Chroma Crate", "Chroma Key", "Glint Blade, Prism Cache, Corrupted Blade, Iron Ingot x5, Mob Spawner x2, Gear Pick"],
                   ["Vote Crate", "Vote Key", "Lucky Head, Voter Helm"]],
    # the granted item's own name and enchantments, in the listing's order (not the entry name "Corrupted Blade")
    "gear-corrupted": [["Blade of Ruin", "Looting III, Sharpness V", "Chroma Crate"]],
    "gear-voter": [["Voter Helm", "Protection IV", "Vote Crate"]],
}


def pair_built(yml=PAIR_YML, listing=PAIR_LIST):
    """{table: rows} for PAIR_TABLES from a repo holding crates.yml bytes and listing.json (None: no listing)."""
    repo = git_repo({**BASE_FILES, LOOT_PATH: yml, LISTING_PATH: listing if listing is None or isinstance(listing, str) else json.dumps(listing)})
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return {tid: thunk()[1] for tid, _, _, _, _, thunk in facts.tables(repo, repo, repo) if tid in PAIR_TABLES}


def edited(change, base=PAIR_LIST):
    out = copy.deepcopy(base)
    change(out)
    return out


def lcrate(listing, cid):
    return next(c for c in listing["crates"] if c["id"] == cid)


def lreward(listing, cid, rid):
    return next(r for r in lcrate(listing, cid)["rewards"] if r["id"] == rid)


def pair_refused(why, words, yml=PAIR_YML, listing=PAIR_LIST):
    """None when the build is refused with a ShapeError naming every word; else the reason."""
    try:
        pair_built(yml, listing)
    except facts.ShapeError as e:
        missing = [w for w in words if not re.search(rf"(?<![\w]){re.escape(w)}(?![\w])", str(e))]
        return f"{why}: the refusal does not name {missing}: {e}" if missing else None
    except Exception as e:  # noqa: BLE001 - a KeyError or TypeError reaching the top is not a refusal
        return f"{why}: {type(e).__name__} reached the top: {e}"
    return f"{why}: accepted, expected a refusal naming {words}"


def a9_clean():
    try:
        got = pair_built()
    except Exception as e:  # noqa: BLE001
        return f"A9.1 clean pair refused or crashed: {type(e).__name__}: {e}"
    icons = [r.icon for r in got["gear-corrupted"] + got["gear-voter"]]
    if got != PAIR_EXPECTED or icons != ["netherite_sword", "iron_helmet"]:
        return f"A9.1 clean pair: {got} icons {icons}"


def a9_no_snbt():
    garbage, n = re.subn(rb"'item:\{[^']*'", b"'item:}}not snbt{{'", PAIR_YML)
    garbage, m = re.subn(rb"display: '[^']*'", b"display: '][ not snbt'", garbage)
    assert (n, m) == (5, 3), (n, m)
    try:
        got = pair_built(garbage, edited(lambda x: x.update(crates_sha256=sha256(garbage))))
    except Exception as e:  # noqa: BLE001
        return f"A9.7 no SNBT: garbage item: / display: strings refused or crashed: {type(e).__name__}: {e}"
    if got != PAIR_EXPECTED:
        return f"A9.7 no SNBT: {got}"


def a9_refusals():
    out = []
    other = sha256(body_bytes(LOOT_PATH, LOOT_YML))
    for yml in (PAIR_YML.replace(b"name: Iron Ingot", b"name: Iron Bar"), PAIR_YML + b"# a comment is an edit of the bytes too\n"):
        out.append(pair_refused("A9.2 stale listing (abuse)", [sha256(yml), PAIR_LIST["crates_sha256"]], yml))
    out.append(pair_refused("A9.2 another server's listing (abuse)", [sha256(PAIR_YML), other],
                            listing=edited(lambda x: x.update(crates_sha256=other))))
    out.append(pair_refused("A9.2 listing missing", ["listing.json"], listing=None))
    for schema in (2, "1", None, 0):
        out.append(pair_refused(f"A9.2 schema {schema!r}", ["listing.json", "schema"], listing=edited(lambda x, s=schema: x.update(schema=s))))
    out.append(pair_refused("A9.2 no schema", ["listing.json", "schema"], listing=edited(lambda x: x.pop("schema"))))
    out.append(pair_refused("A9.2 renamed crate", ["listing.json", "vote_crate"], listing=edited(lambda x: lcrate(x, "vote_crate").update(id="vote_crate2"))))
    out.append(pair_refused("A9.2 missing crate", ["listing.json", "vote_crate"], listing=edited(lambda x: x["crates"].pop())))
    out.append(pair_refused("A9.2 extra crate", ["listing.json", "extra_crate"],
                            listing=edited(lambda x: x["crates"].append({**copy.deepcopy(lcrate(x, "vote_crate")), "id": "extra_crate"}))))

    def swap(x):
        r = lcrate(x, "chroma_crate")["rewards"]
        r[3], r[4] = r[4], r[3]
    out.append(pair_refused("A9.2 reward order", ["listing.json", "chroma_crate", "iron"], listing=edited(swap)))
    out.append(pair_refused("A9.2 missing reward", ["listing.json", "vote_crate", "helm"], listing=edited(lambda x: lcrate(x, "vote_crate")["rewards"].pop())))
    out.append(pair_refused("A9.2 renamed reward", ["listing.json", "vote_crate", "helm"], listing=edited(lambda x: lreward(x, "vote_crate", "helm").update(id="helm2"))))
    out.append(pair_refused("A9.2 reward added by hand (abuse)", ["listing.json", "chroma_crate", "free_elytra"], listing=edited(
        lambda x: lcrate(x, "chroma_crate")["rewards"].append({**copy.deepcopy(lreward(x, "chroma_crate", "shown")), "id": "free_elytra", "name": "Free Elytra"}))))
    out.append(pair_refused("A9.2 one grant more", ["listing.json", "chroma_crate", "blade"],
                            listing=edited(lambda x: lreward(x, "chroma_crate", "blade")["grants"].append({"kind": "command"}))))
    out.append(pair_refused("A9.2 no grant", ["listing.json", "vote_crate", "head"], listing=edited(lambda x: lreward(x, "vote_crate", "head").update(grants=[]))))
    out.append(pair_refused("A9.2 item listed as command", ["listing.json", "chroma_crate", "iron"],
                            listing=edited(lambda x: lreward(x, "chroma_crate", "iron").update(grants=[{"kind": "command"}]))))
    out.append(pair_refused("A9.2 command listed as item", ["listing.json", "chroma_crate", "shown"], listing=edited(
        lambda x: lreward(x, "chroma_crate", "shown").update(grants=copy.deepcopy(lreward(x, "chroma_crate", "iron")["grants"])))))
    out.append(pair_refused("A9.2 pick listed as item", ["listing.json", "chroma_crate", "armour"], listing=edited(
        lambda x: lreward(x, "chroma_crate", "armour").update(grants=lreward(x, "chroma_crate", "armour")["grants"][0]["options"][0]))))
    # Point 4: an empty name anywhere in the listing, no fallback text.
    out.append(pair_refused("A9.4 empty reward name", ["vote_crate", "head"], listing=edited(lambda x: lreward(x, "vote_crate", "head").update(name=""))))
    out.append(pair_refused("A9.4 empty display name", ["vote_crate", "head"], listing=edited(lambda x: lreward(x, "vote_crate", "head")["display"].update(name=""))))
    out.append(pair_refused("A9.4 empty grant name", ["chroma_crate", "iron"], listing=edited(lambda x: lreward(x, "chroma_crate", "iron")["grants"][0].update(name=""))))
    # 9a.2: obfuscated text anywhere is refused (the game scrambles it).
    out.append(pair_refused("A9a.2 obfuscated reward", ["chroma_crate", "named"], listing=edited(lambda x: lreward(x, "chroma_crate", "named").update(obfuscated=True))))
    out.append(pair_refused("A9a.2 obfuscated display", ["chroma_crate", "shown"], listing=edited(lambda x: lreward(x, "chroma_crate", "shown")["display"].update(obfuscated=True))))
    out.append(pair_refused("A9a.2 obfuscated grant", ["chroma_crate", "blade"], listing=edited(lambda x: lreward(x, "chroma_crate", "blade")["grants"][0].update(obfuscated=True))))
    out.append(pair_refused("A9a.2 obfuscated pick option", ["chroma_crate", "armour"],
                            listing=edited(lambda x: lreward(x, "chroma_crate", "armour")["grants"][0]["options"][0][0].update(obfuscated=True))))
    # 9a.3: markup or a formula in listing text is refused as literal crates.yml text is (abuse).
    places = {"reward": lambda x, t: lreward(x, "chroma_crate", "shown").update(name=t),
              "display name": lambda x, t: lreward(x, "chroma_crate", "shown")["display"].update(name=t),
              "display lore": lambda x, t: lreward(x, "chroma_crate", "shown")["display"].update(lore=[t])}
    for text in ("<red>Not Red", "<script>alert(1)</script>", "Gem <3", "R&D Kit", "=1+1", '=HYPERLINK("http://x","y")', "@SUM(1)"):
        for where, put in places.items():
            out.append(pair_refused(f"A9a.3 {where} {text}", ["chroma_crate", "shown"], listing=edited(lambda x, put=put, text=text: put(x, text))))
    try:
        ok = pair_built(listing=edited(lambda x: (places["reward"](x, "+1 Glint Blade"), places["display name"](x, "+1 Glint Blade"))))
        if not ok["smp-crates"][0][2].startswith("+1 Glint Blade, "):
            out.append(f"A9a.3 '+1 Glint Blade' not printed as listed: {ok['smp-crates']}")
    except Exception as e:  # noqa: BLE001
        out.append(f"A9a.3 '+1 Glint Blade' refused: {e}")
    return [r for r in out if r]


def a9_open_many():
    """9b.1: open_many (whole numbers >= 1) is read and never printed; any other shape is refused naming the crate."""
    def with_key(v):
        yml = PAIR_YML.replace(b"    open_event: false\n    pool:\n    - id: shown", b"    open_event: false\n    open_many: " + v + b"\n    pool:\n    - id: shown")
        assert yml != PAIR_YML
        return yml, edited(lambda x: x.update(crates_sha256=sha256(yml)))
    out = []
    try:
        if pair_built(*with_key(b"[5, 10, 20]")) != PAIR_EXPECTED:
            out.append("A9b.1 open_many [5, 10, 20] changed the output")
    except Exception as e:  # noqa: BLE001
        out.append(f"A9b.1 open_many [5, 10, 20] refused or crashed: {type(e).__name__}: {e}")
    for bad in (b"[0, 5]", b"5", b"[2.5]", b"[five]", b"{a: 5}"):
        out.append(pair_refused(f"A9b.1 open_many {bad.decode()}", ["chroma_crate"], *with_key(bad)))
    return [r for r in out if r]


def a9_hidden():
    """9c: the old (f36f1856) tooltip rule, fed by the listing. tooltip_hidden refused; hidden lore always, hidden
    enchantments on an item that has some, refused (namespace optional, as ns(h) was); any other hidden component prints
    as before. A listing that is not JSON, or whose crates or rewards are not lists, is refused naming the file."""
    out = []
    shown = lambda x: lreward(x, "chroma_crate", "shown")["display"]  # noqa: E731
    blade = lambda x: lreward(x, "chroma_crate", "blade")["grants"][0]  # noqa: E731
    iron = lambda x: lreward(x, "chroma_crate", "iron")["grants"][0]  # noqa: E731
    option = lambda x: lreward(x, "chroma_crate", "armour")["grants"][0]["options"][0][0]  # noqa: E731
    for why, rid, at in (("display", "shown", shown), ("grant", "blade", blade), ("pick option", "armour", option)):
        out.append(pair_refused(f"A9c tooltip_hidden {why}", ["chroma_crate", rid], listing=edited(lambda x, at=at: at(x).update(tooltip_hidden=True))))
    for why, rid, at, ids in (("display hides lore", "shown", shown, ["minecraft:lore"]), ("grant without lore hides lore", "iron", iron, ["lore"]),
                              ("enchanted display hides them", "shown", shown, ["minecraft:enchantments"]),
                              ("enchanted grant hides them", "blade", blade, ["enchantments"])):
        out.append(pair_refused(f"A9c hidden: {why}", ["chroma_crate", rid], listing=edited(lambda x, at=at, ids=ids: at(x).update(hidden=ids))))
    other = ["minecraft:attribute_modifiers", "minecraft:trim", "minecraft:unbreakable", "minecraft:stored_enchantments",
             "minecraft:enchantment_glint_override", "minecraft:dyed_color"]
    helm = lambda x: lreward(x, "vote_crate", "helm")["grants"][0]  # noqa: E731
    for why, listing in (("no enchantments to hide", edited(lambda x: iron(x).update(hidden=["minecraft:enchantments"]))),
                         ("other hidden components", edited(lambda x: [at(x).update(hidden=other) for at in (shown, blade, helm)]))):
        try:
            got = pair_built(listing=listing)
            if got != PAIR_EXPECTED:
                out.append(f"A9c hidden: {why} changed the output: {got}")
        except Exception as e:  # noqa: BLE001
            out.append(f"A9c hidden: {why} refused or crashed: {type(e).__name__}: {e}")
    out.append(pair_refused("A9c not JSON", ["listing.json"], listing='{"schema": 1, "crates": ['))
    out.append(pair_refused("A9c crates an object", ["listing.json"], listing=edited(lambda x: x.update(crates={c["id"]: c for c in x["crates"]}))))
    out.append(pair_refused("A9c rewards a string", ["listing.json"], listing=edited(lambda x: lcrate(x, "vote_crate").update(rewards="head, helm"))))
    return [r for r in out if r]


a9_fails = [r for r in (a9_clean(), a9_no_snbt()) if r] + a9_refusals() + a9_open_many() + a9_hidden()

# ---- Amendment 9 point 7: the real files through git (read-only) from the mc-server repository at K7_SMP_REF. A ref that
# does not resolve: a failure, unless K7_ALLOW_NO_K6=1 says to skip on purpose. Scope change (round 14): they were read
# from the K6 unit worktree, which the K6 merge removed; same bytes, same assertions.
SMP_GIT = facts.SMP_REPO


def smp_ref_ok():
    return subprocess.run(["git", "-C", SMP_GIT, "rev-parse", "--verify", "-q", f"{NEW_REF}^{{commit}}"], capture_output=True).returncode == 0
VOTE_HEADS = ("chicken_spawner", "diamond", "elytra", "enchanted_golden_apple", "golden_carrot", "skeleton_spawner")


def a9_real():
    """None when the real-file run holds, else the reason (Amendment 9 point 7)."""
    try:
        if not smp_ref_ok():
            assert os.environ.get("K7_ALLOW_NO_K6") == "1", f"the mc-server ref {NEW_REF} is not in {SMP_GIT}; set K7_ALLOW_NO_K6=1 to skip on purpose"
            print(f"real listing: SKIPPED, no {NEW_REF} in {SMP_GIT} (K7_ALLOW_NO_K6=1)")
        else:
            k6_repo = facts.Repo(SMP_GIT, NEW_REF, [])
            assert k6_repo.git("cat-file", "-e", f"{k6_repo.sha}:{LISTING_PATH}", ok=True) is not None, \
                f"{LISTING_PATH} is not committed at {NEW_REF} in {SMP_GIT}"
            k6_bytes = subprocess.run(["git", "-C", SMP_GIT, "show", f"{NEW_REF}:{LOOT_PATH}"], capture_output=True, check=True).stdout
            k6_listing = json.loads(k6_repo.text(LISTING_PATH))
            assert k6_listing["crates_sha256"] == sha256(k6_bytes), "the committed listing is not the export of the committed crates.yml"
            assert not re.search(r'"(weight|chance)"', k6_repo.text(LISTING_PATH), re.I), "the listing carries a weight"
            k6_loot = k6_repo.yaml(LOOT_PATH)
            k6_by = {lc["id"]: lc["rewards"] for lc in k6_listing["crates"]}
            saved_smp = facts.SMP_REPO
            facts.SMP_REPO = SMP_GIT
            try:
                with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
                    k6_out = {t["id"]: t for t in facts.run(NEW_REF, facts.REFS["kit"], pathlib.Path(d))[0]}
            finally:
                facts.SMP_REPO = saved_smp
            k6_placed = {blk["crate"] for blk in k6_loot.get("blocks") or []}
            for cid in k6_placed:
                lr_all = k6_by[cid]
                assert [str(e["id"]) for e in k6_loot["crates"][cid]["pool"]] == [lr["id"] for lr in lr_all], f"{cid}: listing rewards"
                assert all(lr["name"] for lr in lr_all), f"{cid}: an empty listing name"
            k6_names = wiki_names(k6_loot, k6_listing)
            for cid, c in k6_loot["crates"].items():
                for e, lr in zip(c["pool"], k6_by[cid]):
                    shown = k6_names[cid][str(e["id"])]
                    # 9d.2: the same quantity rule on both sides (a name like "Chroma Key x3" carries its own count)
                    assert re.sub(r" x\d+$", "", fold(shown)) == re.sub(r" x\d+$", "", fold(lr["name"])), (cid, e["id"], shown, lr["name"])
                    assert not re.search("[<>]", shown) and len(shown) <= 256, (cid, e["id"], shown)
            # Point 4: the six vote heads (K6 ruling D1) print the listing's own names, none "Player Head".
            heads = [k6_names["vote_crate"][h] for h in VOTE_HEADS]
            assert all(h and not h.startswith("Player Head") for h in heads), heads
            # The gear tables are the listing's named, enchanted item grants.
            for tid, cid in (("gear-corrupted", "chroma_crate"), ("gear-voter", "vote_crate")):
                want = []
                for lr in k6_by[cid]:
                    items = [g for g in lr["grants"] if g["kind"] == "item"]
                    if len(items) == 1 and items[0]["custom_name"] and items[0]["enchantments"]:
                        want.append((lr["id"], facts.clean(items[0]["name"])))
                assert [r[0] for r in k6_out[tid]["rows"]] == [n for _, n in sorted(want)], (tid, k6_out[tid]["rows"])
            print("real listing: PASS")
    except Exception as e:  # noqa: BLE001 - every failure, the absent listing included, is reported
        return f"A9.7 real files: {type(e).__name__}: {e}"


a9_fails += [r for r in (a9_real(),) if r]


# ---- Amendment 9e (+ 9f): one strict shape table for listing.json, the same in both tools (Tebex listing.test.js).
ITEM_KEYS = ["count", "custom_name", "enchantments", "glint", "hidden", "id", "item_model", "lore", "model_data", "name", "obfuscated",
             "spawner_mobs", "stored_enchantments", "tooltip_hidden", "trim"]
SHAPE = {"top": ["crates", "crates_sha256", "minecraft", "schema"], "crate": ["block", "currency", "id", "name", "rewards"],
         "currency": ["id", "key", "name"], "reward": ["display", "grants", "id", "name", "obfuscated"], "display": ITEM_KEYS,
         "item": sorted(ITEM_KEYS + ["kind"]), "command": ["kind"], "pick": ["kind", "options"], "trim": ["material", "pattern"]}
TABLE = {t: [k] for t, k in SHAPE.items()}


def key_sets(listing):
    """{record type: [distinct sorted key lists]}; pick options are typed by their kind like grants (9f)."""
    out = {}

    def add(t, o):
        out.setdefault(t, [])
        if sorted(o) not in out[t]:
            out[t].append(sorted(o))

    def item(t, o):
        add(t, o)
        if o.get("trim"):
            add("trim", o["trim"])

    def grant(g):
        item("item", g) if g["kind"] == "item" else add(g["kind"], g)
    add("top", listing)
    for c in listing["crates"]:
        add("crate", c)
        add("currency", c["currency"])
        for r in c["rewards"]:
            add("reward", r)
            if r["display"]:
                item("display", r["display"])
            for g in r["grants"]:
                grant(g)
                if g["kind"] == "pick":
                    for opt in g["options"]:
                        for o in opt:
                            grant(o)
    return out


def a9e():
    out = []
    cells_of = lambda cell: re.split(r", (?![^()]*\))", cell)  # noqa: E731 - can_contain, defined further down
    armour = lambda x: lreward(x, "chroma_crate", "armour")["grants"][0]  # noqa: E731
    at = {"top": (lambda x: x, []), "crate": (lambda x: lcrate(x, "vote_crate"), ["vote_crate"]),
          "currency": (lambda x: lcrate(x, "vote_crate")["currency"], ["vote_crate"]),
          "reward": (lambda x: lreward(x, "vote_crate", "helm"), ["vote_crate", "helm"]),
          "display": (lambda x: lreward(x, "chroma_crate", "shown")["display"], ["chroma_crate", "shown"]),
          "item": (lambda x: lreward(x, "chroma_crate", "iron")["grants"][0], ["chroma_crate", "iron"]),
          "egg": (lambda x: lreward(x, "chroma_crate", "egg")["grants"][0], ["chroma_crate", "egg"]),
          "blade": (lambda x: lreward(x, "chroma_crate", "blade")["grants"][0], ["chroma_crate", "blade"]),
          "command": (lambda x: lreward(x, "chroma_crate", "shown")["grants"][0], ["chroma_crate", "shown"]),
          "pick": (armour, ["chroma_crate", "armour"]), "option": (lambda x: armour(x)["options"][0][0], ["chroma_crate", "armour"]),
          "option command": (lambda x: armour(x)["options"][1][0], ["chroma_crate", "armour"]),
          "trim": (lambda x: armour(x)["options"][0][0]["trim"], ["chroma_crate", "armour"])}

    def refused_at(label, where, change, no_id=False):
        get, words = at[where]
        out.append(pair_refused(f"A9e {where} {label}", ["listing.json", *(words[:-1] if no_id else words)],
                                listing=edited(lambda x: change(get(x), x))))

    def accepted(label, where, change):
        try:
            pair_built(listing=edited(lambda x: change(at[where][0](x), x)))
        except Exception as e:  # noqa: BLE001
            out.append(f"A9e {label}: refused or crashed: {type(e).__name__}: {e}")

    def put(k, v):
        return lambda o, x: o.__setitem__(k, v)

    # 1: the table is the clean pair's key sets; a missing or unknown key anywhere is refused.
    if key_sets(PAIR_LIST) != TABLE:
        out.append(f"A9e.1 the shape table is not the clean pair's key sets: {key_sets(PAIR_LIST)}")
    for where, keys in {**SHAPE, "option": SHAPE["item"], "option command": SHAPE["command"]}.items():
        for k in keys:
            refused_at(f"without {k}", where, lambda o, x, k=k: o.pop(k), k == "id" and where in ("crate", "reward"))
        refused_at("with an unknown key", where, put("extra", 1))
    refused_at("kind on a display (abuse)", "display", put("kind", "command"))
    refused_at("kind on a reward (abuse)", "reward", put("kind", "command"))
    # 1: exact JSON types (Python: True == 1 and 0 == False, so a type check, not a value check).
    flags = ["custom_name", "glint", "obfuscated", "tooltip_hidden"]
    for where, ks in {"crate": ["block"], "currency": ["key"], "reward": ["obfuscated"], "display": flags, "item": flags, "option": flags}.items():
        for k in ks:
            for v in ("false", 0, 1, None):
                refused_at(f"{k} {v!r}", where, put(k, v))
    strings = {"top": ["crates_sha256", "minecraft"], "crate": ["name"], "currency": ["id", "name"], "reward": ["name"],
               "display": ["id", "name"], "item": ["id", "name"], "option": ["name"]}
    for where, ks in strings.items():
        for k in ks:
            for v in (5, None, True, ["x"]):
                refused_at(f"{k} {v!r}", where, put(k, v))
    refused_at("schema True", "top", put("schema", True))
    for v in ("Item", "weird", 5, None):
        refused_at(f"kind {v!r}", "item", put("kind", v))
    refused_at("kind 'Command'", "command", put("kind", "Command"))
    refused_at("a pick inside a pick (9f)", "pick", lambda o, x: o["options"].__setitem__(1, [{"kind": "pick", "options": [[{"kind": "command"}]]}]))
    for v in ([], "x", True, 0):
        refused_at(f"display {v!r}", "reward", put("display", v))
    for v in ("1", True, [], {}):
        refused_at(f"model_data {v!r}", "display", put("model_data", v))
    for v in (5, True, []):
        refused_at(f"item_model {v!r}", "display", put("item_model", v))
    for v in ("x", [], 5):
        refused_at(f"trim {v!r}", "option", put("trim", v))
    for v in ("minecraft:zombie", [5], {}, 5):
        refused_at(f"spawner_mobs {v!r}", "egg", put("spawner_mobs", v))
    for where in ("display", "item"):
        for v in ("minecraft:lore", [5], None, {}):
            refused_at(f"hidden {v!r}", where, put("hidden", v))
        for v in ("abc", [123], [None], None):
            refused_at(f"lore {v!r}", where, put("lore", v))
        for k in ("enchantments", "stored_enchantments"):
            for v in ([], "x", None):
                refused_at(f"{k} {v!r}", where, put(k, v))
    accepted("model_data 1.5", "display", put("model_data", 1.5))
    accepted("trim None", "option", put("trim", None))
    accepted("display None on a command reward", "reward", lambda o, x: lreward(x, "chroma_crate", "shown").update(display=None))
    # 1: counts 1..99 (scope change, Amendment 9h point 1: was 1..2147483647; the game's stack limit, real maximum 32;
    # 100 and 5000 join the refused values, the accepted edge moves to 99); NaN / Infinity refused like the store.
    for where in ("display", "item", "option"):
        for v in (0, -3, 2.5, "64", True, None, 100, 5000, 2147483648, 1e20, []):
            refused_at(f"count {v!r}", where, put("count", v))
    text = json.dumps(PAIR_LIST)
    for v in ("NaN", "Infinity", "-Infinity"):
        raw = text.replace('"count": 5', f'"count": {v}')
        assert raw != text
        out.append(pair_refused(f"A9e count {v}", ["listing.json"], listing=raw))
    try:
        top = pair_built(listing=edited(lambda x: lreward(x, "chroma_crate", "iron")["grants"][0].update(count=99)))
        if "Iron Ingot x99" not in cells_of(top["smp-crates"][0][2]):
            out.append(f"A9e count 99 not listed: {top['smp-crates'][0]}")
    except Exception as e:  # noqa: BLE001
        out.append(f"A9e count 99 refused or crashed: {type(e).__name__}: {e}")
    # 1: ids ^minecraft:[a-z0-9_/.]+$ everywhere the tools build a name or an icon from one; levels 1..255.
    for where in ("display", "item", "option"):
        for v in ("minecraft:Iron_Ingot", "evil:iron_ingot", "iron_ingot", 'minecraft:"><img src=x>', "minecraft:", "minecraft:iron ingot"):
            refused_at(f"id {v}", where, put("id", v))
    for eid in ("evil:sharpness", "minecraft:Sharpness", "sharpness", "<script>x</script>"):
        for where in ("display", "item"):
            refused_at(f"enchantment {eid}", where, put("enchantments", {eid: 5}))
    for lv in (0, -1, 256, 2.5, "V", True, None, 1e9):
        refused_at(f"level {lv!r}", "display", put("enchantments", {"minecraft:sharpness": lv}))
        refused_at(f"gear level {lv!r}", "blade", put("enchantments", {"minecraft:sharpness": lv}))
    accepted("level 255", "display", put("enchantments", {"minecraft:sharpness": 255}))
    for h in ("minecraft:LORE", "Minecraft:trim", "trim", "evil:trim"):
        refused_at(f"hidden {h}", "display", put("hidden", [h]))
    for m in ("Gold", "evil:gold", "minecraft:Gold"):
        refused_at(f"trim material {m}", "trim", put("material", m))
    for m in ("minecraft:<b>x", "Zombie", "zombie", "evil:zombie"):
        refused_at(f"spawner mob {m}", "egg", put("spawner_mobs", [m]))
    # 1: malformed containers end in a ShapeError naming the file, never a KeyError / TypeError (breaker A14).
    for raw in ("[]", "null", '"x"', "5", "{}"):
        out.append(pair_refused(f"A9e listing {raw}", ["listing.json"], listing=raw))
    refused_at("crates ['x']", "top", put("crates", ["x"]))
    refused_at("crates [None]", "top", put("crates", [None]))
    refused_at("currency 'x'", "crate", put("currency", "x"))
    for v in (["x"], [[]], [None]):
        refused_at(f"rewards {v!r}", "crate", put("rewards", v))
    for v in ("x", ["x"], [None], {}):
        refused_at(f"grants {v!r}", "item", lambda o, x, v=v: lreward(x, "chroma_crate", "iron").update(grants=v))
    for v in ("x", ["x"], [["x"]], [{"kind": "command"}]):
        refused_at(f"options {v!r}", "pick", put("options", v))
    # 2: non-empty stored_enchantments refused (listing them is a later change).
    for where in ("display", "item", "option"):
        refused_at("stored_enchantments", where, put("stored_enchantments", {"minecraft:sharpness": 5}))
    # 3: a name blank after cleaning, in the listing (pick options too) or in crates.yml.
    for blank in (" ", "   "):
        for where in ("reward", "display", "item", "option"):
            refused_at(f"name {blank!r}", where, put("name", blank))
    for old, new, words in ((b"name: Iron Ingot", b"name: '<b> </b>'", ["chroma_crate", "iron"]),
                            (b"name: <b>Chroma Crate</b>", b"name: <b></b>", ["chroma_crate"]),
                            (b"name: <b>Chroma Crate</b>", b"name: '<b> </b>'", ["chroma_crate"])):
        yml = PAIR_YML.replace(old, new)
        assert yml != PAIR_YML
        out.append(pair_refused(f"A9e.3 crates.yml {new.decode()}", words, yml, edited(lambda x, yml=yml: x.update(crates_sha256=sha256(yml)))))
    # 4: no % in any crate-derived cell (owner's no-rates rule), naming crate and reward.
    out.append(pair_refused("A9e.4 % in a listing reward name", ["chroma_crate", "iron"], listing=edited(lambda x: lreward(x, "chroma_crate", "iron").update(name="Iron 50%"))))
    out.append(pair_refused("A9e.4 % in a gear grant name", ["chroma_crate", "blade"],
                            listing=edited(lambda x: lreward(x, "chroma_crate", "blade")["grants"][0].update(name="Blade 5%"))))
    for old, new, words in ((b"name: <b>Chroma Crate</b>", b"name: 'Chroma 5% Crate'", ["chroma_crate"]),
                            (b"name: Vote Key", b"name: 'Vote 5% Key'", ["vote_crate"])):
        yml = PAIR_YML.replace(old, new)
        assert yml != PAIR_YML
        out.append(pair_refused(f"A9e.4 crates.yml {new.decode()}", words, yml, edited(lambda x, yml=yml: x.update(crates_sha256=sha256(yml)))))
    # 5: the wiki pins one sha: a ref that moves after the Repo is made changes nothing it reads.
    try:
        repo = git_repo({**BASE_FILES, LOOT_PATH: PAIR_YML, LISTING_PATH: json.dumps(PAIR_LIST)})
        yml_b = PAIR_YML.replace(b"name: Iron Ingot", b"name: Iron Bar")
        list_b = edited(lambda x: (x.update(crates_sha256=sha256(yml_b)), lreward(x, "chroma_crate", "iron").update(name="Iron Bar")))
        pathlib.Path(repo.path, LOOT_PATH).write_bytes(yml_b)
        pathlib.Path(repo.path, LISTING_PATH).write_text(json.dumps(list_b), encoding="utf-8")
        for args in (["-c", "core.autocrlf=false", "add", "-A"], ["-c", "user.name=k7", "-c", "user.email=k7@test", "commit", "-qm", "moved"]):
            subprocess.run(["git", "-C", repo.path, *args], check=True, capture_output=True)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            pinned = {t: th()[1] for t, _, _, _, _, th in facts.tables(repo, repo, repo) if t in PAIR_TABLES}
            fresh = facts.Repo(repo.path, "HEAD", [])
            moved = {t: th()[1] for t, _, _, _, _, th in facts.tables(fresh, fresh, fresh) if t in PAIR_TABLES}
        if pinned != PAIR_EXPECTED or "Iron Bar x5" not in moved["smp-crates"][0][2]:
            out.append(f"A9e.5 the wiki read another commit than the one it pinned: {pinned} / {moved}")
    except Exception as e:  # noqa: BLE001
        out.append(f"A9e.5 pinned sha: {type(e).__name__}: {e}")
    # 6: AB5, 5000 characters of listing text come out bounded.
    long = "y" * 5000
    try:
        got = pair_built(listing=edited(lambda x: (lreward(x, "chroma_crate", "iron").update(name=long),
                                                   lreward(x, "chroma_crate", "blade")["grants"][0].update(name=long))))
        cells = [n for n in cells_of(got["smp-crates"][0][2]) if n.startswith("yyy")] + [r[0] for r in got["gear-corrupted"]]
        if len(cells) != 2 or not all(c.startswith("yyy") and len(c) <= 256 for c in cells):
            out.append(f"A9e.6 unbounded listing text: {[len(c) for c in cells]}")
    except Exception as e:  # noqa: BLE001
        out.append(f"A9e.6 5000-character listing name refused or crashed: {type(e).__name__}: {e}")
    # 7: the README lists the 9c, not-JSON and 9e refusals.
    readme = (pathlib.Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    section = next((s for s in readme.split("\n## ") if s.startswith("Wiki facts:")), "")
    missing = [w for w in ("tooltip_hidden", "hidden", "not JSON", "stored_enchantments", "minecraft:", "255", "1..99", "blank", "`%`")
               if w not in section]
    if missing:
        out.append(f"A9e.7 README does not mention {missing}")
    # 1: the real SMP listing has exactly the table's key sets (a new exporter field fails here) and passes.
    if smp_ref_ok():
        try:
            k6 = facts.Repo(SMP_GIT, NEW_REF, [])
            if key_sets(json.loads(k6.text(LISTING_PATH))) != TABLE:
                out.append(f"A9e.1 the real listing's key sets differ from the table: {key_sets(json.loads(k6.text(LISTING_PATH)))}")
        except Exception as e:  # noqa: BLE001
            out.append(f"A9e.1 real listing key sets: {type(e).__name__}: {e}")
    elif os.environ.get("K7_ALLOW_NO_K6") != "1":
        out.append(f"A9e.1 real listing key sets: no {NEW_REF} in {SMP_GIT}; set K7_ALLOW_NO_K6=1 to skip on purpose")
    return [r for r in out if r]


a9_fails += a9e()


def a9h():
    """Amendment 9h: tighter ids and item_model, counts 1..99 (5.0 / 1e2 refused), % on every name reaching a wiki cell,
    deep nesting refused (breaker recheck r10, attacks/K7-r10)."""
    out = []
    armour = lambda x: lreward(x, "chroma_crate", "armour")["grants"][0]["options"][0][0]  # noqa: E731
    at = {"display": (lambda x: lreward(x, "chroma_crate", "shown")["display"], ["chroma_crate", "shown"]),
          "item": (lambda x: lreward(x, "chroma_crate", "iron")["grants"][0], ["chroma_crate", "iron"]),
          "blade": (lambda x: lreward(x, "chroma_crate", "blade")["grants"][0], ["chroma_crate", "blade"]),
          "egg": (lambda x: lreward(x, "chroma_crate", "egg")["grants"][0], ["chroma_crate", "egg"]),
          "option": (armour, ["chroma_crate", "armour"]), "trim": (lambda x: armour(x)["trim"], ["chroma_crate", "armour"])}

    def refused_at(label, where, k, v):
        get, words = at[where]
        out.append(pair_refused(f"A9h {where} {label}", ["listing.json", *words], listing=edited(lambda x: get(x).__setitem__(k, v))))

    def accepted(label, where, k, v):
        try:
            pair_built(listing=edited(lambda x: at[where][0](x).__setitem__(k, v)))
        except Exception as e:  # noqa: BLE001
            out.append(f"A9h {label}: refused or crashed: {type(e).__name__}: {e}")
    # 1 (R10-1): no / or . in item, enchantment, mob and trim ids; hidden keeps them.
    for v in ("minecraft:../../public/favicon", "minecraft:a/b", "minecraft:a.b", "minecraft:.."):
        for where in ("display", "item", "option"):
            refused_at(f"id {v}", where, "id", v)
        refused_at(f"enchantment {v}", "display", "enchantments", {v: 3})
        refused_at(f"gear enchantment {v}", "blade", "enchantments", {v: 3})
        refused_at(f"spawner mob {v}", "egg", "spawner_mobs", [v])
        refused_at(f"trim material {v}", "trim", "material", v)
        refused_at(f"trim pattern {v}", "trim", "pattern", v)
    accepted("hidden minecraft:painting/variant", "display", "hidden", ["minecraft:painting/variant"])
    # 1: item_model namespace:path as the real file has it.
    for v in ("minecraft:../x", "chromatic:ia_auto/../x", "/abs", "chromatic:/abs", "chromatic:ia_auto" + chr(92) + "x", "chromatic",
              "Chromatic:x", "http://x/y", "chromatic:ia_auto//x", "chromatic:ia_auto/x.png", ""):
        refused_at(f"item_model {v!r}", "display", "item_model", v)
    for v in ("chromatic:ia_auto/chromatic_spear", "halloween:ia_auto/stake_out", "living_prism:ia_auto/living_prism_spear"):
        accepted(f"item_model {v}", "display", "item_model", v)
    # 1: counts written 5.0 / 1e2 refused, as the store must (R10-8).
    text = json.dumps(PAIR_LIST)
    for v in ("5.0", "1e2", "5e0", "0.5e1"):
        raw = text.replace('"count": 5', f'"count": {v}')
        assert raw != text
        out.append(pair_refused(f"A9h count {v}", ["listing.json"], listing=raw))
    # 2 (R10-2): % in a currency that prices no crate reaches smp-kits / battlepass cells: refused naming it.
    yml = PAIR_YML.replace(b"  vote_key:\n", b"  bonus_key:\n    provider: key\n    name: Bonus 50% Key\n  vote_key:\n")
    assert yml != PAIR_YML
    listing = json.dumps(edited(lambda x: x.update(crates_sha256=sha256(yml))))
    # (BattlePass cells print the reward's own rewards.yml name and only the key's icon, so no key name reaches them.)
    for label, extra in (("smp-kits", {"plugins/Essentials/kits.yml": {"kits": {"vipplus": {"delay": 86400, "items": ["/cratekey give {USERNAME} bonus_key 2"]}}}}),):
        try:
            res, _ = built(git_repo({**BASE_FILES, **extra, LOOT_PATH: yml, LISTING_PATH: listing}))
            out.append(f"A9h.2 % in an unused currency via {label}: accepted, cells {json.dumps(res, ensure_ascii=False)[:300]}")
        except facts.ShapeError as e:
            if "bonus_key" not in str(e):
                out.append(f"A9h.2 % via {label}: the refusal does not name bonus_key: {e}")
        except Exception as e:  # noqa: BLE001
            out.append(f"A9h.2 % via {label}: {type(e).__name__} reached the top: {e}")
    # 3 (R10-3): too deep to parse is a named refusal, no RecursionError.
    deep = text.replace('"minecraft": "26.2"', '"minecraft": ' + "[" * 100000 + "]" * 100000)
    assert deep != text
    out.append(pair_refused("A9h.3 deep nesting", ["listing.json"], listing=deep))
    return [r for r in out if r]


a9_fails += a9h()


def a9i():
    """Amendment 9i point 2: a crates.yml nested too deeply to parse is a ShapeError naming crates.yml (breaker r11 V6)."""
    out = []
    flow = PAIR_YML.replace(b"rarities: [COMMON]", b"rarities: " + b"[" * 100000 + b"]" * 100000)
    block = PAIR_YML.replace(b"rarities: [COMMON]\n", b"rarities:\n" + b"".join(b" " * (i + 1) + b"-\n" for i in range(3000)))
    for label, yml in (("flow", flow), ("block", block)):
        assert yml != PAIR_YML
        out.append(pair_refused(f"A9i.2 deep crates.yml ({label})", ["crates.yml"], yml, edited(lambda x, yml=yml: x.update(crates_sha256=sha256(yml)))))
    return [r for r in out if r]


a9_fails += a9i()


def a9j():
    """Amendment 9j: `retired` on a crate is a YAML boolean, read and changing no output; anything else is refused naming
    crate and key."""
    def with_key(v):
        yml = PAIR_YML.replace(b"    open_event: false\n    pool:\n    - id: shown", b"    open_event: false\n    retired: " + v + b"\n    pool:\n    - id: shown")
        assert yml != PAIR_YML
        return yml, edited(lambda x: x.update(crates_sha256=sha256(yml)))
    out = []
    for v in (b"true", b"false"):
        try:
            if pair_built(*with_key(v)) != PAIR_EXPECTED:
                out.append(f"A9j retired: {v.decode()} changed the output")
        except Exception as e:  # noqa: BLE001
            out.append(f"A9j retired: {v.decode()} refused or crashed: {type(e).__name__}: {e}")
    for v in (b"maybe", b"1", b"'true'", b'"false"', b"~", b"[true]"):
        out.append(pair_refused(f"A9j retired: {v.decode()}", ["chroma_crate", "retired"], *with_key(v)))
    return [r for r in out if r]


a9_fails += a9j()


def ref_ok(ref):
    return subprocess.run(["git", "-C", facts.SMP_REPO, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"],
                          capture_output=True).returncode == 0


# Amendment 9c: the old-path identity check runs before the listing assert, so a missing listing cannot hide it
# (order only; the assertion is unchanged).
if ref_ok(OLD_REF):
    with tempfile.TemporaryDirectory() as a:
        old_out = facts.run(OLD_REF, facts.REFS["kit"], pathlib.Path(a))[0]
    # Amendment 8 point 5: origin/main's old path (ExcellentCrates) builds byte-identically to the pre-unit wiki. sha256
    # of its mc-server tables without "ref", recorded by the round 8 test writer by running facts.run with the tools/ of
    # the pre-unit commit b1173292 and of 8e6af124 (equal); keyed by the mc-server origin/main commit (its whole input).
    OLD_SHA = {"a5de62b29cfa6b8b9592cfa20fd81b497f5b9ddc": "5a96bb622bec2784afbb481903809e51312b42e969f0e49c2662c97c7717ffd0"}
    old_sha = hashlib.sha256(json.dumps(sorted(({k: v for k, v in t.items() if k != "ref"} for t in old_out
                                                if t["source"].startswith("mc-server:")), key=lambda t: t["id"]),
                                        sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    old_commit = subprocess.run(["git", "-C", facts.SMP_REPO, "rev-parse", f"{OLD_REF}^{{commit}}"], capture_output=True,
                                text=True).stdout.strip()
    if old_commit in OLD_SHA:
        assert old_sha == OLD_SHA[old_commit], f"the wiki output for origin/main (old path) changed (sha256 {old_sha})"
    else:
        print(f"old path: no recorded output for mc-server {OLD_REF} {old_commit} (sha256 {old_sha})")
assert not a9_fails, "\n".join(a9_fails)
print("listing checks: PASS")


def entry_name(lr):
    """The listing reward's name, cleaned, and counted the way reward_name counts a single given stack (the quantity
    is what is granted). Scope change (Amendment 9 point 1): the name and count were read from the entry's display / item:
    SNBT with test-local readers; they are the listing's now (same ref as crates.yml)."""
    text = re.sub(r" X(\d+)$", r" x\1", facts.clean(lr["name"]))
    items = [g for g in lr["grants"] if g["kind"] == "item"]
    count = items[0]["count"] if len(items) == 1 else 1
    if count > 1 and not re.search(r"\bx\d+$|^\d+x\b|^[\d,]+ ", text):
        text += f" x{count}"
    return text


def can_contain(cell):
    return re.split(r", (?![^()]*\))", cell)  # "Armour trims (A, B)" stays one item


if not (ref_ok(OLD_REF) and ref_ok(NEW_REF)):
    print(f"real crates: skipped, mc-server ref {OLD_REF} or {NEW_REF} not found")
else:
    with tempfile.TemporaryDirectory() as b:
        new_out, _, _, _, new_blocked = facts.run(NEW_REF, facts.REFS["kit"], pathlib.Path(b))
    old_t, new_t = {t["id"]: t for t in old_out}, {t["id"]: t for t in new_out}
    smp_new = facts.Repo(facts.SMP_REPO, NEW_REF, [])
    loot = smp_new.yaml(LOOT_PATH)
    listing = json.loads(smp_new.text(LISTING_PATH))  # Amendment 9: committed beside crates.yml at the same ref
    by_crate = {lc["id"]: lc["rewards"] for lc in listing["crates"]}
    placed = {blk["crate"] for blk in loot.get("blocks") or []}
    titles = {cid: facts.clean(c["name"]) for cid, c in loot["crates"].items()}
    ids = sorted(i for i in set(old_t) | set(new_t) if i in ("smp-crates", "smp-kits") or i.startswith(("battlepass-", "gear-")))

    # (b) the report
    show = lambda v: ("(none)" if v is None else json.dumps(v, ensure_ascii=False)).replace("|", "\\|")  # noqa: E731
    groups = {g: [] for g in ("Crates only in one listing", "Rewards only in the old listing", "Rewards only in the new listing",
                              "Key name changed", "Other table rows changed (gear Obtained, kits, battle pass)", "Icons changed")}
    row = lambda g, t, k, c, x, y: groups[g].append(f"| {t} | {show(k)} | {c} | {show(x)} | {show(y)} |")  # noqa: E731
    o_crates = {r[0]: r for r in (old_t.get("smp-crates") or {}).get("rows", [])}
    n_crates = {r[0]: r for r in (new_t.get("smp-crates") or {}).get("rows", [])}
    icons_of = lambda t: dict(zip((r[0] for r in t["rows"]), t.get("icons") or [None] * len(t["rows"])))  # noqa: E731
    o_icons, n_icons = icons_of(old_t["smp-crates"]), icons_of(new_t["smp-crates"])
    summary = [f"- {cid} ({titles[cid]}): {'placed' if cid in placed else 'not placed, not listed'}, "
               f"{len(c['pool'])} entries in crates.yml" for cid, c in loot["crates"].items()]
    for title in dict.fromkeys([*o_crates, *n_crates]):
        o, n = o_crates.get(title), n_crates.get(title)
        if not o or not n:
            row("Crates only in one listing", "smp-crates", title, "crate", o and "listed", n and "listed")
            continue
        if o[1] != n[1]:
            row("Key name changed", "smp-crates", title, "Key", o[1], n[1])
        if o_icons[title] != n_icons[title]:  # Amendment 3, point 2: the key icons (key material, an absent fact)
            row("Icons changed", "smp-crates", title, "key icon", o_icons[title], n_icons[title])
        old_names, new_names = can_contain(o[2]), can_contain(n[2])
        lower = lambda xs: {x.lower() for x in xs}  # noqa: E731
        for x in old_names:
            if x.lower() not in lower(new_names):
                row("Rewards only in the old listing", "smp-crates", title, "Can contain", x, None)
        for x in new_names:
            if x.lower() not in lower(old_names):
                row("Rewards only in the new listing", "smp-crates", title, "Can contain", None, x)
    for tid in ids:
        if tid == "smp-crates":
            continue
        o, n = old_t.get(tid), new_t.get(tid)
        if not o or not n:
            row("Other table rows changed (gear Obtained, kits, battle pass)", tid, None, "table", o and "written", n and "written")
            continue
        o_rows = {r[0]: (r, i) for r, i in zip(o["rows"], o.get("icons") or [None] * len(o["rows"]))}
        n_rows = {r[0]: (r, i) for r, i in zip(n["rows"], n.get("icons") or [None] * len(n["rows"]))}
        for k in dict.fromkeys([*o_rows, *n_rows]):
            if k not in o_rows or k not in n_rows:
                row("Other table rows changed (gear Obtained, kits, battle pass)", tid, k, "row",
                    (o_rows.get(k) or [None])[0], (n_rows.get(k) or [None])[0])
                continue
            for col, x, y in zip(o["columns"], o_rows[k][0], n_rows[k][0]):
                if x != y:
                    row("Other table rows changed (gear Obtained, kits, battle pass)", tid, k, col, x, y)
            if o_rows[k][1] != n_rows[k][1]:
                row("Icons changed", tid, k, "icon", o_rows[k][1], n_rows[k][1])
    body = "\n".join([f"mc-server {OLD_REF} @ {(old_t.get('smp-crates') or {}).get('ref')} (ExcellentCrates) -> {NEW_REF} @ "
                      f"{smp_new.sha} ({LOOT_PATH}). Reported, not asserted: the owner reads this before any publish.", "",
                      *summary] +
                     [line for g, rows in groups.items()
                      for line in ["", f"### {g} ({len(rows)})", "", "| table | row | column | old | new |", "|---|---|---|---|---|", *rows]])
    old_doc = DIFF.read_text(encoding="utf-8") if DIFF.exists() else "# K7 real-data difference (old value -> new value)\n"
    kept = [s for s in re.split(r"\n(?=## )", old_doc) if not s.startswith(SECTION)]
    DIFF.write_text("\n".join(kept + [f"{SECTION}\n\n{body}\n"]), encoding="utf-8")
    section = next(s for s in re.split(r"\n(?=## )", DIFF.read_text(encoding="utf-8")) if s.startswith(SECTION))
    assert all(re.search(rf"^- {cid} \(", section, re.M) for cid in loot["crates"]), "a crate of crates.yml is missing from the report"
    icon_group = section.split("### Icons changed")[1]
    for title in set(o_crates) & set(n_crates):
        if o_icons[title] != n_icons[title]:
            assert f"| smp-crates | {show(title)} | key icon |" in icon_group, f"key icon of {title} missing from the report"
    print(f"real crates: report written to {DIFF}")

    # Amendment 9d.3 (W1): the game names trims "<X> Armor Trim"; the Chroma Crate row keeps its grouped "Armour trims
    # (...)" item, the trims in listing order, identical to that group at website 7f31f252, and no trim listed alone.
    want_trims = [m.group(1) for m in (re.match(r"^(\w+) Armor Trim$", facts.clean(lr["name"])) for lr in by_crate["chroma_crate"]) if m]
    old_rows = json.loads(subprocess.run(["git", "-C", str(pathlib.Path(__file__).resolve().parents[1]), "show", "7f31f252:src/wiki/facts/smp-crates.json"],
                                         capture_output=True, check=True, text=True, encoding="utf-8").stdout)["rows"]
    old_group = [x for r in old_rows if r[0] == "Chroma Crate" for x in can_contain(r[2]) if x.startswith("Armour trims (")]
    chroma_items = can_contain(next(r for r in new_t["smp-crates"]["rows"] if r[0] == titles["chroma_crate"])[2])
    assert len(want_trims) == 18 and old_group == [f"Armour trims ({', '.join(want_trims)})"], (want_trims, old_group)
    assert old_group[0] in chroma_items and not any("Armor Trim" in x for x in chroma_items), ("W1", chroma_items)

    # (a) the run branch states what crates.yml grants: placed crates only, every entry once, in pool order.
    assert new_t["smp-crates"]["source"] == f"mc-server:{LOOT_PATH}", new_t["smp-crates"]["source"]
    expected = []
    for cid in placed:
        c = loot["crates"][cid]
        names = [entry_name(lr) for lr in by_crate[cid]]
        trims = [m.group(1) or m.group(2) for m in map(facts.TRIM.match, names) if m]
        names = [x for x in names if not facts.TRIM.match(x)] + ([f"Armour trims ({', '.join(trims)})"] if trims else [])
        expected.append([titles[cid], facts.clean(loot["currencies"][c["currency"]]["name"]), ", ".join(dict.fromkeys(names))])
    assert new_t["smp-crates"]["rows"] == sorted(expected), (new_t["smp-crates"]["rows"], sorted(expected))
    assert all(not re.search("[<>]", n) and len(n) <= 256 for r in new_t["smp-crates"]["rows"] for n in can_contain(r[2])), "AB5"
    # Point 7: every entry's wiki name against the listing's name (folded), and against the store's shown name.
    wiki = wiki_names(loot, listing)
    for cid, c in loot["crates"].items():
        for e, lr in zip(c["pool"], by_crate[cid]):
            local = fold(lr["name"])
            assert re.sub(r" x\d+$", "", fold(wiki[cid][e["id"]])) == re.sub(r" x\d+$", "", local), (cid, e["id"], wiki[cid][e["id"]], local)
    sibling = pathlib.Path(__file__).resolve().parents[2] / "_orch-Tebex-Update-20261129-smp-crates-K7"
    tebex = next((d for d in (os.environ.get("K7_TEBEX_DIR"), sibling, "F:/Work/minecraft/Tebex-Update")
                  if d and pathlib.Path(d, "src/extract/crates.js").exists()), None)
    if tebex is None:
        print("cross-tool names: skipped, no Tebex-Update checkout (set K7_TEBEX_DIR)")
    else:
        script = ("import { openRepo } from './src/git.js'; import { loadCrates } from './src/extract/crates.js';"
                  "import { createIconResolver } from './src/extract/icons.js';"
                  f"const repo = openRepo({json.dumps(facts.SMP_REPO)}, process.env.K7_REF);"
                  "const { crates } = loadCrates(repo, createIconResolver(repo));"
                  "console.log(JSON.stringify(Object.fromEntries(Object.entries(crates).map(([c, v]) =>"
                  " [c, Object.fromEntries(v.rewards.map((r) => [r.id, [r.name, r.qty]]))]))));")
        out = subprocess.run(["node", "--input-type=module", "-e", script], cwd=tebex, capture_output=True, text=True,
                             encoding="utf-8", env={**os.environ, "K7_REF": NEW_REF})
        assert out.returncode == 0, out.stderr[-500:]
        store = json.loads(out.stdout)
        for cid, c in loot["crates"].items():
            for e in c["pool"]:
                name, qty = store[cid][e["id"]]
                w = fold(wiki[cid][e["id"]])
                w = w[:-len(f" x{qty}")] if qty > 1 and w.endswith(f" x{qty}") else w
                assert w == fold(name), (f"{cid}/{e['id']}: wiki {wiki[cid][e['id']]!r} vs store {name!r}", str(tebex))
    def gear_entry(lr):  # Amendment 9: one item grant with a custom name and enchantments, as the listing says
        items = [g for g in lr["grants"] if g["kind"] == "item"]
        return facts.clean(items[0]["name"]) if len(items) == 1 and items[0]["custom_name"] and items[0]["enchantments"] else None
    for tid, cid in (("gear-corrupted", "chroma_crate"), ("gear-voter", "vote_crate")):
        rows = new_t[tid]["rows"]
        assert [r[0] for r in rows] == [n for _, n in sorted((lr["id"], gear_entry(lr)) for lr in by_crate[cid]
                                                             if gear_entry(lr))], (tid, rows)
        assert cid not in placed or all(titles[cid] in r[-1] for r in rows), (tid, rows)
    # A piece a placed crate's entry gives (not a pick bundle) names that crate under Obtained.
    gear_rows = {r[0]: r for i in ids if i.startswith("gear-") and i in new_t for r in new_t[i]["rows"]}
    for cid in placed:
        for e in loot["crates"][cid]["pool"]:
            for g in e.get("grants") or []:
                m = facts.GIVEPIECE.match(g.removeprefix("command:"))
                if m and m.group(1).startswith(("Chromatic", "LivingPrism", "Halloween")):  # the gear-* AE families
                    piece = facts.clean(smp_new.yaml(f"plugins/AdvancedEnchantments/armorSets/{m.group(1)}.yml")["items"][m.group(2).lower()]["name"])
                    assert piece in gear_rows and titles[cid] in gear_rows[piece][-1], (cid, e["id"], piece, gear_rows.get(piece))

    # AC5: no weight, chance or percentage from the real new file in any crate-derived table.
    weights = {w for c in loot["crates"].values() for e in c["pool"]
               for w in [e["weight"], *(p["weight"] for p in e.get("pick") or [])]}
    crate_json = json.dumps([new_t[i] for i in ids if i in new_t], ensure_ascii=False)
    assert not [w for w in weights if w >= 1000 and str(w) in crate_json], "a pool weight reached a wiki table"
    assert not [m for m in new_blocked for i in ids if m.startswith(f"table {i} ")], new_blocked
    assert not re.search(r"%|weight|chance", json.dumps(new_t["smp-crates"]["rows"]), re.I), new_t["smp-crates"]["rows"]

# Amendment 6 point 9: the breaker r3 repro shapes are one change each to the K6 file read through git; no copy of the
# real file is committed. The anchor must exist and the change must land inside that entry.
def in_entry(text, entry, old, new):
    at = text.find(f"\n    - id: {entry}\n")
    assert at >= 0, f"no entry {entry} in the K6 file"
    nxt, i = text.find("\n    - id: ", at + 1), text.find(old, at)
    assert i > at and (nxt < 0 or i < nxt), f"{old} is not in entry {entry}"
    return text[:i] + new + text[i + len(old):]


def in_crate(text, crate, old, new):
    at = text.find(f"\n  {crate}:\n")
    i = text.find(old, at)
    assert at >= 0 and i > at, f"{old} is not in crate {crate}"
    return text[:i] + new + text[i + len(old):]


# Scope change (Amendment 9a ruling 4): REAL_SHA, the byte identity of the wiki output for the K6 crates.yml blob
# 85055a29 (original intent: the real file's output is pinned), went; new protection: the Amendment 9 real-file check at
# the end (the K6 ref) plus K7-real-diff.md (Amendment 9 point 6).
if not ref_ok(NEW_REF):
    print(f"repro files: skipped, no mc-server ref {NEW_REF}")
else:
    real_text = facts.Repo.text

    real_raw = getattr(facts.Repo, "raw", None)

    def run_with(text, out_dir):
        """facts.run on the K7_SMP_REF tree with crates.yml replaced by text, and the real listing.json re-hashed to it
        (Amendment 9a ruling 4: only crates_sha256 changes, so the YAML rule under test is what refuses). Patched: Repo.text,
        and Repo.raw (bytes) if the tool reads the committed bytes through one."""
        def text_at(self, path):
            if self.path == facts.SMP_REPO and path == LOOT_PATH:
                return text
            if self.path == facts.SMP_REPO and path == LISTING_PATH:
                return json.dumps({**json.loads(real_text(self, path)), "crates_sha256": sha256(text.encode("utf-8"))})
            return real_text(self, path)
        facts.Repo.text = text_at
        if real_raw:
            facts.Repo.raw = lambda self, path: (text_at(self, path).encode("utf-8") if self.path == facts.SMP_REPO
                                                 and path in (LOOT_PATH, LISTING_PATH) else real_raw(self, path))
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                return facts.run(NEW_REF, facts.REFS["kit"], pathlib.Path(out_dir))[0]
        finally:
            facts.Repo.text = real_text
            if real_raw:
                facts.Repo.raw = real_raw

    def run_refused(text, words, out_dir):
        try:
            run_with(text, out_dir)
        except facts.ShapeError as e:
            assert all(w in str(e) for w in words), (words, str(e))
        else:
            raise AssertionError(f"no ShapeError naming {words}")

    def refused_or(text, words, out_dir, check):
        try:
            got = {t["id"]: t for t in run_with(text, out_dir)}
        except facts.ShapeError as e:
            assert all(w in str(e) for w in words), (words, str(e))
        else:
            check(got)

    k6 = facts.Repo(facts.SMP_REPO, NEW_REF, []).text(LOOT_PATH)
    with tempfile.TemporaryDirectory() as d:
        base = {t["id"]: t for t in run_with(k6, d)}
    # Scope change (Amendment 9 point 1): count:2.5f on a grant (cut-latent), unprefixed component ids on a gear grant
    # (cut-gear) and escaped surrogates in a display name (cut-surrogate) were SNBT edits; the wiki reads no SNBT, so they
    # went (the Amendment 9 no-SNBT check protects it). The YAML repros stay.
    LIMIT_010 = ("chromatic_spear", "      icon: minecraft:netherite_spear\n",
                 "      icon: minecraft:netherite_spear\n      limit:\n        global: 010\n")
    with tempfile.TemporaryDirectory() as d:
        # limit.global 010 (cut-latent): only [1-9][0-9]* decimal text (Amendment 6 point 2; read as 8 in round 5).
        run_refused(in_entry(k6, "chromatic_spear", "      icon: minecraft:netherite_spear\n",
                             "      icon: minecraft:netherite_spear\n      limit:\n        global: 010\n"), ("chroma_crate", "chromatic_spear"), d)
        # repeatable: no (cut-latent): false as SnakeYAML reads it, or refused naming the crate.
        refused_or(in_crate(k6, "vote_crate", "repeatable: false", "repeatable: no"), ("vote_crate",), d, lambda got: None)
    # A failed run leaves the previous files exactly as they were: a refused file (refused naming crate and entry), and a
    # table that cannot be written (the breaker r3 F5 crash) after other tables were built. Scope change (Amendment 9
    # point 1): the refused file was a lone surrogate in display SNBT; it is limit.global 010 now (same protection).
    with tempfile.TemporaryDirectory() as d:
        first, last = base_ids = [next(iter(base)), list(base)[-1]]
        before = {f"{i}.json": f"previous {i}\n" for i in base_ids}
        for f, body in before.items():
            pathlib.Path(d, f).write_text(body, encoding="utf-8")
        run_refused(in_entry(k6, *LIMIT_010), ("chroma_crate", "chromatic_spear"), d)
        assert {f.name: f.read_text(encoding="utf-8") for f in pathlib.Path(d).iterdir()} == before, "refused file"
        real_with_icons = facts.with_icons

        def unwritable(t):  # the last table carries a lone surrogate, which no UTF-8 file can hold
            if t["id"] == last:
                t["rows"] = [[*t["rows"][0][:-1], "\ud800"], *t["rows"][1:]]
            return real_with_icons(t)
        facts.with_icons = unwritable
        try:
            run_with(k6, d)
        except Exception:
            pass
        else:
            raise AssertionError("a table no file can hold was written")
        finally:
            facts.with_icons = real_with_icons
        assert {f.name: f.read_text(encoding="utf-8") for f in pathlib.Path(d).iterdir()} == before, "write failure"
    # Amendment 6 point 8: an error in the replace loop (one output path is a directory) restores every file already
    # replaced: all previous files byte-identical, exit non-zero, one line, no traceback.
    with tempfile.TemporaryDirectory() as d:
        cli = [sys.executable, "-B", "tools/wiki/facts.py", "--smp-ref", NEW_REF, "--out", d]
        first_run = subprocess.run(cli, capture_output=True, text=True, encoding="utf-8")
        assert first_run.returncode == 0, first_run.stderr[-500:]
        files = sorted(pathlib.Path(d).glob("*.json"))
        blocker = files[len(files) // 2]
        blocker.unlink()
        blocker.mkdir()
        (blocker / "keep").write_text("x", encoding="utf-8")
        snapshot = {f.name: f.read_bytes() for f in pathlib.Path(d).iterdir() if f.is_file()}
        names = sorted(f.name for f in pathlib.Path(d).iterdir())
        again = subprocess.run(cli, capture_output=True, text=True, encoding="utf-8")
        assert again.returncode != 0, "a failed replace loop exited 0"
        assert "Traceback" not in again.stdout + again.stderr, again.stderr[-800:]
        assert len(again.stderr.strip().splitlines()) == 1, again.stderr[-800:]
        assert sorted(f.name for f in pathlib.Path(d).iterdir()) == names, "files added or removed"
        assert {f.name: f.read_bytes() for f in pathlib.Path(d).iterdir() if f.is_file()} == snapshot, "a previous file changed"

    # Amendment 7 point 8: ANY failure in the write phase, KeyboardInterrupt included, puts every previous table back,
    # removes a table that did not exist before, and deletes nothing a restore needs (a failed restore keeps its copy).
    # The fault is raised by os.replace / os.rename (pathlib's replace and rename call them) on the nth move onto a
    # .json path; with restore_fails, the move after it raises too.
    real_replace, real_rename = os.replace, os.rename

    def failed_run(d, nth, exc, restore_fails=False):
        seen = []

        def mover(real):
            def move(src, dst, *a, **k):
                if str(dst).endswith(".json"):
                    seen.append(str(dst))
                    if len(seen) == nth or (restore_fails and len(seen) == nth + 1):
                        raise exc
                return real(src, dst, *a, **k)
            return move
        os.replace, os.rename = mover(real_replace), mover(real_rename)
        try:
            run_with(k6, d)
        except BaseException:  # noqa: BLE001 - the failure reaches the caller (the CLI turns it into exit 1, one line)
            pass
        else:
            raise AssertionError("a failed write phase returned normally")
        finally:
            os.replace, os.rename = real_replace, real_rename
        assert len(seen) >= nth, f"only {len(seen)} tables were moved into place; the fault never fired"
        return {f.name: f.read_bytes() for f in pathlib.Path(d).iterdir()}

    def previous(d, drop=None):
        """A full run's tables, each rewritten as 'previous <name>' so a restored file differs from a new one."""
        run_with(k6, d)
        for f in pathlib.Path(d).iterdir():
            f.unlink() if f.name == drop else f.write_bytes(f"previous {f.name}\n".encode("utf-8"))
        return {f.name: f.read_bytes() for f in pathlib.Path(d).iterdir()}

    with tempfile.TemporaryDirectory() as d:  # interrupted on the 5th table: every previous file back, nothing left over
        before = previous(d)
        assert failed_run(d, 5, KeyboardInterrupt()) == before, "KeyboardInterrupt in the replace loop"
    with tempfile.TemporaryDirectory() as d:  # the first restore fails too: its previous content must survive somewhere
        before = previous(d)
        after = failed_run(d, 5, OSError("disk"), restore_fails=True)
        assert set(before.values()) <= set(after.values()), "a previous table was deleted when its restore failed"
        assert sum(after.get(n) == b for n, b in before.items()) >= len(before) - 1, "more than the failed restore is not back"
    with tempfile.TemporaryDirectory() as d:  # a table absent before the run is removed again after a late failure
        before = previous(d, drop=sorted(f"{i}.json" for i in base)[-1])
        after = failed_run(d, len(before), OSError("disk"))
        assert after == before, f"after a failed run: {sorted(set(after) ^ set(before))} added or removed, or a file changed"
    print("repro files: PASS")


# Scope change (Amendment 9a ruling 1): the COMPONENT_SHAPES check and its test-local SNBT reader went with
# COMPONENT_SHAPES. Scope change (Amendment 9 point 4): the blank-profile head exception check went with the exception;
# new protection: the Amendment 9 real-file check (the six vote heads print the listing's non-empty names).
# Amendment 8 point 2 (8a ruling 2): a key currency pricing two crates is refused (case a8_two_crates_one_key.yml); any
# other provider (the kit's tokens / arena-tokens pricing prism, mythic, arsenal) is untouched: pricing a second crate
# changes nothing about how the first is read or refused.
def tokens_file(n):
    return ("currencies:\n  t: {provider: arena-tokens, name: Tokens}\nrarities: [COMMON]\ncrates:\n" + "".join(
        f"  c{i}:\n    name: Crate {i}\n    currency: t\n    price: 1\n    pool:\n    - {{id: r1, name: Prize, icon: minecraft:stone,"
        f" rarity: COMMON, weight: 1, grants: ['item:{{count:1,id:\"minecraft:stone\"}}']}}\n" for i in range(1, n + 1))
        + "blocks: [{world: spawn, x: 0, y: 0, z: 0, crate: c1}]\n")


def tokens_outcome(text):
    try:
        got = wiki_read(text)
    except facts.ShapeError as e:
        return ("refused", str(e))
    return ([r for r in got["rows"] if r[0] == "Crate 1"], got["names"].get("c1"))


assert tokens_outcome(tokens_file(2)) == tokens_outcome(tokens_file(1)), (tokens_outcome(tokens_file(2)), tokens_outcome(tokens_file(1)))

# ---- Amendment 8 point 4: the write phase. Each table goes to .tmp and os.replace over its target; rollback copies
# are made by copy before the first replace; on any failure every replaced table is restored and a table absent before
# is removed; an error inside the handler does not skip the remaining restores; the message names what could not be
# restored and never says the previous files are kept when one was not; copies are deleted only on success.
# The run builds four real tables once (cached), so each fault position costs one write phase. A step is one call of
# os.replace / os.rename / os.unlink / os.remove / shutil.copyfile / copy / copy2 on a path in the output directory
# (pathlib's replace / unlink call them); the fault fires right before or right after the nth step.
if not ref_ok(NEW_REF):
    print(f"write phase: skipped, no mc-server ref {NEW_REF}")
else:
    FEW = ("smp-crates", "smp-kits", "gear-corrupted", "gear-voter")
    ABSENT = "gear-voter.json"  # absent before every faulted run
    real_tables, table_cache = facts.tables, {}

    def few_tables(*repos):
        for tid, title, repo, src, jars, thunk in real_tables(*repos):
            if tid in FEW:
                yield tid, title, repo, src, jars, (lambda tid=tid, thunk=thunk: copy.deepcopy(
                    table_cache[tid] if tid in table_cache else table_cache.setdefault(tid, thunk())))

    STEPS = [(os, "replace"), (os, "rename"), (os, "unlink"), (os, "remove"), (shutil, "copyfile"), (shutil, "copy"),
             (shutil, "copy2")]

    def write_phase(d, fault=lambda n, name, args, when: None):
        """facts.main into d with fault(n, name, args, 'before'|'after') around the nth step: (exit code or the
        exception that escaped main, stderr, steps)."""
        root, n, saved = os.path.normcase(os.path.abspath(d)), [0], [(m, a, getattr(m, a)) for m, a in STEPS]

        def wrap(real, name):
            def step(*args, **kw):
                ours = any(isinstance(x, (str, os.PathLike)) and os.path.normcase(os.path.abspath(os.fspath(x))).startswith(root)
                           for x in args[:2])
                if ours:
                    n[0] += 1
                    fault(n[0], name, args, "before")
                r = real(*args, **kw)
                if ours:
                    fault(n[0], name, args, "after")
                return r
            return step
        for m, a, real in saved:
            setattr(m, a, wrap(real, a))
        facts.tables, err = few_tables, io.StringIO()
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")  # main reconfigures stdout
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = facts.main(["--smp-ref", NEW_REF, "--out", d])
        except BaseException as e:  # noqa: BLE001 - reported to the caller, which asserts on it
            code = e
        finally:
            for m, a, real in saved:
                setattr(m, a, real)
            facts.tables = real_tables
        return code, err.getvalue(), n[0]

    def files(d):
        return {f.name: f.read_bytes() for f in pathlib.Path(d).iterdir() if f.is_file()}

    def prepared(d, new):
        for name in new:
            if name != ABSENT:
                pathlib.Path(d, name).write_bytes(f"previous {name}\n".encode("utf-8"))
        return files(d)

    with tempfile.TemporaryDirectory() as d:
        code, msg, _ = write_phase(d)
        assert code == 0, (code, msg)
        new = files(d)
    assert sorted(new) == sorted(f"{t}.json" for t in FEW), sorted(new)
    with tempfile.TemporaryDirectory() as d:  # success over previous tables: only the new tables, no .tmp, no copy left
        prepared(d, new)
        code, msg, total = write_phase(d)
        assert code == 0 and files(d) == new, (code, msg, sorted(files(d)))
    assert total >= len(FEW), f"only {total} file steps seen; the write phase does not use os.replace / shutil copies"
    # A KeyboardInterrupt right after each step: exit 1, one line, and every previous table present and either all
    # previous (the absent one removed) or all new; never missing, never a mix.
    for k in range(1, total + 1):
        with tempfile.TemporaryDirectory() as d:
            before = prepared(d, new)

            def interrupt(n, name, args, when, k=k):
                if n == k and when == "after":
                    raise KeyboardInterrupt
            code, msg, _ = write_phase(d, interrupt)
            after = files(d)
            assert code == 1 and len(msg.strip().splitlines()) == 1 and "Traceback" not in msg, (k, code, msg)
            tables = {name: after.get(name) for name in new}
            all_previous = all(tables[name] == before[name] for name in before) and tables[ABSENT] is None
            assert all_previous or tables == new, (k, {name: (b or b"(missing)")[:40] for name, b in tables.items()})
    # An error inside the handler does not skip the remaining restores: the last table's replace fails, then the first
    # restore fails too. Every other previous table is back, the absent one is gone, the failed one's previous bytes
    # survive in a file in the directory, and the one line names it without saying the previous files are kept.
    with tempfile.TemporaryDirectory() as d:
        before = prepared(d, new)
        state = {"moves": 0, "fired": False, "failed": None}

        def disk(n, name, args, when):
            dst = os.fspath(args[1]) if len(args) > 1 else ""
            if when != "before" or not dst.endswith(".json"):
                return
            if not state["fired"] and name in ("replace", "rename"):
                state["moves"] += 1
                if state["moves"] == len(FEW):
                    state["fired"] = True
                    raise OSError("disk full")
            elif state["fired"] and state["failed"] is None:
                state["failed"] = os.path.basename(dst)
                raise OSError("file locked")
        code, msg, _ = write_phase(d, disk)
        after = files(d)
        failed = state["failed"]
        assert state["fired"] and failed in before, (state, msg)
        assert code == 1 and len(msg.strip().splitlines()) == 1, (code, msg)
        assert all(after.get(name) == b for name, b in before.items() if name != failed), "a restore after the failed one was skipped"
        assert ABSENT not in after, "a table absent before survived the failed run"
        assert before[failed] in after.values(), f"the previous {failed} was deleted although its restore failed"
        assert failed.removesuffix(".json") in msg and "previous files are kept" not in msg, msg
    print("write phase: PASS")

SCRATCH.cleanup()
print("wiki_crates_test: PASS")

