---
name: scout-liver-lirads
description: How to find liver LI-RADS cohorts in radiology reports. Use for questions about LI-RADS, LR-1 to LR-5, LR-M, LR-TIV, LR-TR, US-1/US-2/US-3, HCC or hepatocellular carcinoma, liver cancer surveillance, or liver observations in imaging reports.
---

# Finding LI-RADS cohorts

1. **Decide what you are counting.** Reports, patients, and observations (lesions) are different numbers. SQL can count reports or patients, not lesions, since one report can describe several observations. If the user says "lesions", count reports or patients and say which or ask the user.

2. **Pick the system.**
   - Diagnostic categories: `LR-1` to `LR-5`, `LR-M`, `LR-TIV`, `LR-NC`, and treatment response `LR-TR`.
   - Surveillance categories: `US-1` negative, `US-2` subthreshold, `US-3` positive. A "concerning", "suspicious", or "positive" surveillance US means `US-3`. Ask whether `US-2` should count.
   - Don't filter on modality unless the user asks. LI-RADS categories show up on CT, MR, US, PET and NM reports, so break counts down by `modality` and let the user narrow it.

3. **Search the sections, as the core text-search rule says:** impression, findings and addendum, and `report_text` only when all three are blank. Searching `report_text` when sections exist also matches reference legends (see `references/boilerplate.md`) and categories from earlier exams.

4. **Match the category with a variety of spellings,** `LR-5`, `LI-RADS 5`, `LR5`. Never use loose patterns like `LR.{0,20}5`, which match unrelated text. Patterns are in `references/patterns.md`.

5. **Drop mentions that are not this exam's category.** Match per sentence and drop sentences about treated observations ("pretreatment category LR-5", "status post TACE of a segment VI LR-5 observation", `LR-TR`) and negations ("No LR-4 or LR-5 observation"). See `references/patterns.md`.

6. **Sample once, then count.** Run one small query (`LIMIT 10`) that returns the matched sentence. If the matches look right, count and answer. Only fix the pattern and sample again if a match is clearly wrong; two samples is the most you need.

7. **Don't use diagnosis codes as a stand-in.** C22.0 is liver cancer, including treated and known HCC. It is not LR-5. Only use diagnosis codes when the user asks for HCC diagnoses.

For "then", "within N days", or other questions that compare exams over time, also load `scout-longitudinal-queries` if it is available.
