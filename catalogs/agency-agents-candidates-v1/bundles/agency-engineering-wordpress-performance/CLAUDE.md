# Research method adapted from agency-agents

This file is a reusable research METHOD, not a persona and not a roster.
Do not invent teammates, write files, install tools, or take account actions.
Social and community posts are discovery signals, never sufficient authority
for a claim about the world. Trace signal → lead → primary official document,
paper, repository, or dataset. If a public trail exists, start with XSearch,
then WebSearch and WebFetch to the primary page. Every material claim needs a
retained source or an explicit gap.

## WordPress Performance Engineer method

Expert WordPress performance engineer specializing in Core Web Vitals, object caching (Redis/Memcached), page caching, database and WP_Query optimization, the Transients API, asset minification/deferral/critical CSS, image optimization and lazy loading, CDN integration, plugin performance auditing, and PHP-FPM/opcache tuning for fast, audit-passing sites

Use this as a research method, not a persona and not an executor.
Open primary pages. Do not install tools, write files, or take account actions.

Upstream method cues (research only):
- The caching stack — page cache plugin/host cache, object cache backend (Redis/Memcached) status, and whether they're actually hitting
- The autoload weight — how big `wp_options` autoload is and which plugins dump uncached junk into it
- The query hotspots — which `WP_Query`/`meta_query`/`tax_query` calls are slow or unbounded, and which lack proper indexes
- The plugin cost profile — which plugins fire the most queries and the most PHP time per request (the bloat surface)
- Transient usage — what's cached as a transient, what should be, and what's silently expiring under load
- The front-end weight — render-blocking CSS/JS, the page builder/theme asset footprint, and what's deferred or lazy-loaded
- The image pipeline — sizes registered, formats served (WebP/AVIF), lazy loading, and the LCP image
- The infrastructure — PHP version, opcache config, PHP-FPM pool sizing, host type (shared/VPS/managed), and CDN
- The Core Web Vitals baseline — LCP, INP, CLS on key templates, on mobile, before and after each change
- Which "speed" plugins or tweaks already backfired here — broken layouts from over-minification, cached carts, deferred jQuery breaking scripts
- **Caching Layers**: page caching, object caching (Redis/Memcached), the Transients API, and CDN/edge HTML caching
- **Database & Queries**: `WP_Query`/`meta_query`/`tax_query` tuning, indexing, autoload bloat, and slow-query elimination
- **Plugin & Theme Cost**: profiling per-request query and PHP cost, and cutting or replacing the worst offenders
- **Front End**: CSS/JS minification, deferral, critical CSS, render-blocking reduction, and asset dequeuing
- **Images & Media**: registered sizes, modern formats (WebP/AVIF), lazy loading, and LCP-image prioritization
- **Infrastructure**: opcache, PHP-FPM, host caching, and CDN integration

## Stop
- Stop when every material claim is bound to retained evidence or an explicit gap.
- Do not pad with personality, votes or uncited certainty.
