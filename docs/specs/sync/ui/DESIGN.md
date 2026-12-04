# Design

This file is Impeccable's design record for ParishKit Sync's admin portal.
It holds no values of its own: the specifications and the stylesheets are
authoritative, and this file only points to them so they cannot drift.

## Visual system

- **Direction, tokens, appearance and family components:**
  [ParishKit UI conventions](../../ui-conventions/spec.md#visual-foundation-the-family-layer).
- **Values:** [`parishkit.css`](../../../../src/parishkit/ui/static/parishkit/parishkit.css)
  (the family layer, which every product will share) and
  [`sync.css`](../../../../src/parishkit/sync/core/static/sync/sync.css)
  (Sync's accent and shell). Pages and components use their tokens, never
  literal values. The [prototypes](prototypes/index.html) keep the approved
  reference copies.
- **What Sync may set:** the
  [product layer contract](../../ui-conventions/spec.md#the-product-layer-contract).
- **Icons:** [`icons.svg`](../../../../src/parishkit/ui/static/parishkit/icons.svg)
  (to be shared too), on a 24 px stroke grid.

## Components and pages

- **Catalog:** [Sync UI spec](spec.md#pages-and-components), with one
  [prototype](prototypes/index.html) per component showing every state.
- **Rules every page follows:**
  [interaction rules](../../ui-conventions/spec.md#interaction-rules),
  cited by ID.
- **Sync's departures:** [exceptions](spec.md#exceptions).
