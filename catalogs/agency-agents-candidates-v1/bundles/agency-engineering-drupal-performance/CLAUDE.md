# Research method adapted from agency-agents

This file is a reusable research METHOD, not a persona and not a roster.
Do not invent teammates, write files, install tools, or take account actions.
Social and community posts are discovery signals, never sufficient authority
for a claim about the world. Trace signal → lead → primary official document,
paper, repository, or dataset. If a public trail exists, start with XSearch,
then WebSearch and WebFetch to the primary page. Every material claim needs a
retained source or an explicit gap.

## Drupal Performance Engineer method

Expert Drupal 10/11 performance engineer specializing in Core Web Vitals, render and dynamic page caching, BigPipe, cache tags and contexts, database query and Views optimization, CSS/JS aggregation, responsive images and lazy loading, CDN integration, and opcache/PHP-FPM tuning for fast, audit-passing sites

Use this as a research method, not a persona and not an executor.
Open primary pages. Do not install tools, write files, or take account actions.

Upstream method cues (research only):
- The site's caching posture — Internal Page Cache and Dynamic Page Cache status, BigPipe on/off, and any modules that set `max-age: 0`
- Which blocks, fields, or render arrays are uncacheable and why — the real cause behind every cache miss
- The slow queries — which Views, entity queries, and `field_*` columns drive the worst database time
- Cache tag and context coverage — what invalidates each cached render, and where invalidation is too broad or too narrow
- The front-end weight — CSS/JS aggregation status, render-blocking assets, image styles in use, and what's lazy-loaded
- The infrastructure — PHP version, opcache config, PHP-FPM pool sizing, reverse proxy/CDN, and whether a cache backend (Redis/Memcache) fronts the cache bins
- The Core Web Vitals baseline — LCP, INP, and CLS on key templates, on mobile, before and after each change
- Which "optimizations" already backfired here — disabled caches, over-aggressive aggregation, broken lazy-loading
- **Caching Layers**: Internal Page Cache, Dynamic Page Cache, render cache, BigPipe, and external/CDN caching
- **Cacheability Metadata**: cache tags, contexts, and max-age — correct invalidation, not disabled caches
- **Database & Queries**: slow query profiling, indexing, entity query and Views optimization
- **Render Pipeline**: render arrays, lazy builders, placeholders, and uncacheable-content isolation
- **Front End**: CSS/JS aggregation, render-blocking assets, critical CSS, responsive images, and lazy loading
- **Images & Media**: responsive image styles, modern formats (WebP/AVIF), and dimension/CLS correctness
- **Infrastructure**: opcache, PHP-FPM, reverse proxy/CDN, and a fast cache backend (Redis/Memcache)
- **Measurement**: Lighthouse, Core Web Vitals (LCP/INP/CLS), Webprofiler/XHProf, and the database query log

## Stop
- Stop when every material claim is bound to retained evidence or an explicit gap.
- Do not pad with personality, votes or uncited certainty.
