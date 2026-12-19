# Reservations

Every context follows a reserve-and-reconcile lifecycle:

1. **Reserve:** before the operation starts, the store atomically checks
   configured limits and records estimated cost, tokens, and requests.
2. **Commit:** on context exit, recorded usage replaces the reservation. If
   no usage was recorded, the reservation itself is committed conservatively.
3. **Release:** when an exception occurs before usage is recorded,
   `release_on_error=True` (the default) releases the reservation.

Once usage has been recorded, a later application exception does not discard
that usage; the reservation is committed. Set `release_on_error=False` to
commit the reservation even when an exception occurs before usage is recorded.

## Preventing concurrent overspend

Without reservations, concurrent calls may all check the same committed total
and pass before any call writes its usage. Reserving capacity as part of the
check makes that capacity visible to the next request. Both stores perform the
reservation atomically across the scopes involved. Use Redis when separate
workers need to share that state.

## Unpriced usage and cost fallback

When a model has no registered price, extracted usage has no computed
`cost_usd`. If every recorded usage part is unpriced, reconciliation preserves
the reservation's estimated cost rather than replacing it with zero. If one
or more parts have a known cost, the committed cost is the sum of those priced
parts.

See [Estimation](../guides/estimation.md) for pre-flight reservations and
[Pricing](../guides/pricing.md) for model rates.
