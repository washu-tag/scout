# Text that matches but isn't a finding

## Reference legends

Some reports append a legend that lists every category, so a full-text search matches all of them:

```
US LI-RADS 2024 REFERENCE:
US Category:
US-1 Negative: No evidence of hepatocellular carcinoma (HCC).
US-2 Subthreshold: Observation detected that may warrant short-interval US surveillance...
US-3 Positive: Observation detected that may warrant multi-phase contrast-enhanced imaging...

Visualization Score:
A. No or minimal limitations...
```

Search the impression first. If you must search full text, cut the legend off first:

```sql
regexp_replace(report_text, '(?is)US LI-RADS[^\n]*REFERENCE:.*', '')
```
