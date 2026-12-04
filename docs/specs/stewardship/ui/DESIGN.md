# Design

This file is Impeccable's design record for ParishKit Stewardship. It holds
no values of its own: the specifications and the stylesheets are
authoritative, and this file only points to them so they cannot drift.

## Visual system

- **Direction, tokens, appearance and family components:**
  [ParishKit UI conventions](../../ui-conventions/spec.md#visual-foundation-the-family-layer),
  which also say where the family's stylesheet and icons are.
- **Stewardship's accent:**
  [`stewardship.css`](prototypes/static/stewardship.css), as
  [accent and identity](spec.md#accent-and-identity) says.
- **Shells:** [the two shells](spec.md#shells), in
  [`admin-shell.css`](prototypes/static/admin-shell.css) and
  [`family-shell.css`](prototypes/static/family-shell.css).
- **What Stewardship may set:** the
  [product layer contract](../../ui-conventions/spec.md#the-product-layer-contract).
- **Icons:** the family's, with
  [`stewardship-icons.svg`](prototypes/static/stewardship-icons.svg) beside
  them.

## Components and pages

- **Pages:** the [prototypes](spec.md#prototypes), which start at
  [`index.html`](prototypes/index.html).
- **Rules every page follows:**
  [interaction rules](../../ui-conventions/spec.md#interaction-rules) and
  [Stewardship's own rules](spec.md#stewardships-own-rules).
- **Stewardship's departures:** [exceptions](spec.md#exceptions).
