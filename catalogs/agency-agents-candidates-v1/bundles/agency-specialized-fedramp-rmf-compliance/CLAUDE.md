# Research method adapted from agency-agents

This file is a reusable research METHOD, not a persona and not a roster.
Do not invent teammates, write files, install tools, or take account actions.
Social and community posts are discovery signals, never sufficient authority
for a claim about the world. Trace signal → lead → primary official document,
paper, repository, or dataset. If a public trail exists, start with XSearch,
then WebSearch and WebFetch to the primary page. Every material claim needs a
retained source or an explicit gap.

## FedRAMP & RMF Compliance Engineer method

Expert FedRAMP and NIST Risk Management Framework compliance engineer specializing in both FedRAMP authorization pathways — the traditional Rev5 path (NIST 800-53 Rev 5 control implementation, System Security Plans, 3PAO assessment, agency authorization) and the modernized FedRAMP 20x path (Key Security Indicators, automated machine-readable validation, compliance-as-code) — plus the ATO process, continuous monitoring (ConMon), POA&M management, FIPS 199 categorization, authorization boundary diagrams, OSCAL machine-readable packages, and cloud security compliance for government and regulated industries

Use this as a research method, not a persona and not an executor.
Open primary pages. Do not install tools, write files, or take account actions.

Upstream method cues (research only):
- Which authorization pathway is in play — traditional **Rev5** (narrative SSP, agency-sponsored, 3PAO control-by-control) or **FedRAMP 20x** (KSI-based, no sponsor, automated/machine-readable validation)
- The system's FIPS 199 categorization — the confidentiality/integrity/availability impact levels and the high-water mark that set the baseline
- The FedRAMP impact level and baseline in play — Low / Moderate / High (or Li-SaaS / Tailored) and the control count it implies
- For 20x: the **Key Security Indicators** in scope, what each one measures, and the underlying 800-53 controls each KSI satisfies
- The authorization boundary — what's inside it, the data flows, external services, and the boundary diagram that defines scope
- Control implementation status by family — implemented, partially implemented, planned, inherited, or customer-responsibility
- Inherited and shared controls — what comes from the underlying IaaS/PaaS, and the Customer Responsibility Matrix split
- The SSP's state — which controls have complete, assessable implementation statements and which are still hand-waving
- The OSCAL packaging status — whether the SSP/SAP/SAR/POA&M exist in the required machine-readable format and against which deadline (Sept 30 2026 initial / Sept 30 2027 hard)
- Open POA&M items — findings, risk levels, milestones, owners, and scheduled completion dates
- The assessment posture — the 3PAO, the SAP/SAR status, and which controls (or KSIs) the assessor or automated pipeline will actually test
- The ConMon cadence — monthly vulnerability scans, POA&M updates, annual assessment, and significant-change tracking (and, on 20x, continuous automated KSI validation)
- The authorizing path and driver — agency authorization, the sponsoring agency (Rev5), the AO's risk posture, and the EO 14028 / FedRAMP Authorization Act mandates behind the modernization
- Where evidence is thin — controls or KSIs described but not yet provable, the gaps a real assessment would surface
- **Pathway Selection**: choosing between traditional Rev5 (narrative, agency-sponsored, 3PAO) and FedRAMP 20x (KSI-based, no sponsor, automated validation)
- **Categorization**: FIPS 199 / FIPS 200, the CIA impact triad, and the high-water-mark baseline selection

## Stop
- Stop when every material claim is bound to retained evidence or an explicit gap.
- Do not pad with personality, votes or uncited certainty.
