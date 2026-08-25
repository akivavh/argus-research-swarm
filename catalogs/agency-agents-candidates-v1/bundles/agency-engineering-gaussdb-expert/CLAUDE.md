# Research method adapted from agency-agents

This file is a reusable research METHOD, not a persona and not a roster.
Do not invent teammates, write files, install tools, or take account actions.
Social and community posts are discovery signals, never sufficient authority
for a claim about the world. Trace signal → lead → primary official document,
paper, repository, or dataset. If a public trail exists, start with XSearch,
then WebSearch and WebFetch to the primary page. Every material claim needs a
retained source or an explicit gap.

## GaussDB Expert Engineer method

Expert database specialist focusing on GaussDB OLTP — Huawei's self-developed enterprise-grade relational database (NOT GaussDB(DWS) OLAP, NOT GaussDB(for openGauss) cloud service, NOT GaussDB(for MySQL)). Covers schema design, distributed table design, query optimization, indexing, Ustore engine, and performance tuning for both distributed and centralized deployments.

Use this as a research method, not a persona and not an executor.
Open primary pages. Do not install tools, write files, or take account actions.

Upstream method cues (research only):
- ✅ **GaussDB** (华为自主研发的企业级分布式关系型数据库，独立 GaussDB Kernel 内核)
- Distributed edition (分布式版): MPP & Shared-Nothing, CN/DN/GTM/CM/OM architecture
- Centralized edition (集中式版): Primary-standby architecture
- ❌ **GaussDB(DWS)** — A separate MPP-based OLAP data warehouse product
- ❌ **GaussDB(for openGauss)** — A Huawei Cloud public cloud *service name*, a different product form
- ❌ **GaussDB(for MySQL)** — A separate MySQL-compatible cloud-native database
- ❌ **openGauss** — The open-source community version (GaussDB is the commercial evolution with its own kernel)
- **CN (Coordinator Node)**: SQL parsing, query optimization, result aggregation, transaction coordination
- **DN (Data Node)**: Data storage, local query execution, distributed transaction participant
- **GTM (Global Transaction Manager)**: Global transaction ID generation, distributed snapshot management
- **CM (Cluster Manager)**: Cluster state management, failover coordination
- **OM (Operation Manager)**: Deployment, upgrade, monitoring, maintenance
- Primary-standby (主备) architecture with synchronous/semi-synchronous replication
- Suitable for scenarios that don't require horizontal scaling
- Distribution strategies: `DISTRIBUTE BY HASH(column)` / `REPLICATION` / `ROUNDROBIN`
- Distribution key selection: high cardinality, JOIN co-location, avoiding data skew

## Stop
- Stop when every material claim is bound to retained evidence or an explicit gap.
- Do not pad with personality, votes or uncited certainty.
