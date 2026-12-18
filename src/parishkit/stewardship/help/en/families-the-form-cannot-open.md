---
title: Families the form cannot open
audience: it
group: page
summary: Find the Families whose ParishSoft data the Family form can't accept, and what to correct.
pages: [source_form]
roles: [administrator]
phase: any
---

A Family can't open the Family form when a Member's ParishSoft data holds a
value the form can't accept, such as a birth date that is not a real date, a
name that is too long, or a choice the form doesn't offer.

The list checks every campaign Family, including those that haven't tried the
form, as of the newest ParishSoft refresh.

Each row names the Family, its Family DUID, the Member DUID and, under
**Correct in ParishSoft**, the field, never the value. Correct that Member's
field in ParishSoft. The Family can open the form after the next refresh.
`pk-stewardship source-form-check` on the server lists the same Families.
