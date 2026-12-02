import { createServer } from 'vite';
import render from 'preact-render-to-string';
import { execFileSync } from 'child_process';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'fs';
import { dirname, resolve } from 'path';
import { h } from 'preact';
import { headFor, indexablePages, llmsTxt, robotsTxt, sitemapXml } from './src/data/seo.js';
import { factIds, wikiFacts, wikiPages } from './src/wiki/index.js';

// The auctions page fetches these at runtime, so a build with them missing
// succeeds and then shows an empty market on the deployed site. Fail here
// instead. In CI the deploy workflow generates them by reading the live
// database, falling back to the last deployed snapshot if it is unreachable,
// so reaching this point means both of those went wrong.
//
// Only the items tab is required. The Market document (stockroom.json) is
// newer than the first deploys and its tab renders an explicit empty state
// without it, which beats refusing to publish the rest of the site over it.
const required = ['dist/market/index.json', 'dist/market/meta.json'];

const pages = [
  { module: '/src/App.jsx', export: 'default', dist: 'dist/index.html' },
  { module: '/src/pages/SmpPage.jsx', export: 'SmpPage', dist: 'dist/smp/index.html' },
  { module: '/src/pages/PvpPage.jsx', export: 'PvpPage', dist: 'dist/pvp/index.html' },
  { module: '/src/pages/PvpPlayerPage.jsx', export: 'PvpPlayerPage', dist: 'dist/pvp/player/index.html' },
  { module: '/src/pages/FaqPage.jsx', export: 'FaqPage', dist: 'dist/faq/index.html' },
  { module: '/src/pages/StorePage.jsx', export: 'StorePage', dist: 'dist/store/index.html' },
  { module: '/src/pages/PrivacyPage.jsx', export: 'PrivacyPage', dist: 'dist/privacy/index.html' },
  { module: '/src/pages/VotePage.jsx', export: 'VotePage', dist: 'dist/vote/index.html' },
  { module: '/src/pages/AuctionsPage.jsx', export: 'AuctionsPage', dist: 'dist/auctions/index.html' },
  { module: '/src/pages/DungeonPage.jsx', export: 'DungeonPage', dist: 'dist/dungeon/index.html' },
];

const server = await createServer({
  appType: 'custom',
  server: { middlewareMode: true },
});

for (const { module, export: exportName, dist } of pages) {
  const mod = await server.ssrLoadModule(module);
  const Component = mod[exportName];
  const markup = render(h(Component, null));
  const file = resolve(dist);
  const html = readFileSync(file, 'utf-8');
  writeFileSync(file, html.replace('<div id="app"></div>', `<div id="app">${markup}</div>`));
  console.log(`[ssg] ${dist}`);
}

// The wiki: every route is written from the one built shell (dist/wiki/index.html), with its own
// head from src/data/seo.js swapped in for the shell's /wiki/ head.
{
  const { WikiArticle, WikiChanges, WikiHome } = await server.ssrLoadModule('/src/pages/WikiPage.jsx');
  const ctx = { faq: JSON.parse(readFileSync(resolve('src/data/faq.json'), 'utf-8')), config: JSON.parse(readFileSync(resolve('src/config.json'), 'utf-8')) };
  const shell = readFileSync(resolve('dist/wiki/index.html'), 'utf-8');
  const base = headFor('/wiki/', ctx);
  if (!shell.includes(base)) throw new Error('[ssg] dist/wiki/index.html does not hold the /wiki/ head');
  const wiki = wikiPages();
  const routes = [
    ['/wiki/', h(WikiHome, { pages: wiki })],
    ['/wiki/changes/', h(WikiChanges, { pages: wiki })],
    ...wiki.map((page) => [page.route, h(WikiArticle, { page, pages: wiki, facts: Object.fromEntries(factIds(page).map((id) => [id, wikiFacts(id)])) })]),
  ];
  for (const [route, vnode] of routes) {
    const file = resolve(`dist${route}index.html`);
    mkdirSync(dirname(file), { recursive: true });
    // Functions as replacements, so a `$` in page text is never read as a replace pattern.
    writeFileSync(file, shell.replace(base, () => headFor(route, ctx)).replace('<div id="app"></div>', () => `<div id="app">${render(vnode)}</div>`));
  }
  console.log(`[ssg] ${routes.length} wiki pages`);
}

await server.close();

// Crawl files, from the same page list as every page's head (src/data/seo.js).
// A page's <lastmod> is the date of the last commit that touched its sources.
// Without git (or with the paths untracked) it falls back to the build date.
// A shallow clone (actions/checkout's default depth of 1) sees one commit, so
// every page gets that commit's date: still a real, recent date.
const today = new Date().toISOString().slice(0, 10);
function lastCommitDay(paths) {
  try {
    const out = execFileSync('git', ['log', '-1', '--format=%cI', '--', ...paths], { encoding: 'utf-8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
    return /^\d{4}-\d{2}-\d{2}/.test(out) ? out.slice(0, 10) : today;
  } catch {
    return today;
  }
}
const lastmods = Object.fromEntries(indexablePages().map((p) => [p.route, lastCommitDay(p.sources)]));
writeFileSync(resolve('dist/sitemap.xml'), sitemapXml(lastmods));
writeFileSync(resolve('dist/robots.txt'), robotsTxt());
writeFileSync(resolve('dist/llms.txt'), llmsTxt());
console.log(`[ssg] dist/sitemap.xml, dist/robots.txt, dist/llms.txt (lastmod ${JSON.stringify(lastmods)})`);

const missing = required.filter((file) => !existsSync(resolve(file)));
if (missing.length) {
  console.error(`\n[ssg] missing market data: ${missing.join(', ')}`);
  console.error('[ssg] locally: run `npm run market` first. in CI: check the fetch and fallback steps.\n');
  process.exit(1);
}
