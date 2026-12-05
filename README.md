# Faultline Queue

**Transactional job processing and recovery** · [Inspectable Systems](https://github.com/jorgescu/jorgescu/blob/main/INSPECTABLE_SYSTEMS.md)

A Java 21 / PostgreSQL laboratory for crash recovery, transactional outbox, fencing tokens, idempotency and retries. The historical crash-after-commit fixture recorded one durable intent and one modeled recipient effect despite a retry.

## Verification boundary

The native integration suite passed in a later review, but a separate benchmark rerun failed an assertion. The exact cause remains unresolved. External effects require their own idempotency guarantees.

## Release status

Initial public documentation. The complete development tree, build assets and hosted CI have not yet been published or verified here. The archived development revision is `f843e5a9e82ca58b5753c1af75212c6ea370de43` (not a commit in this repository yet).

No outbound open-source license has been assigned at this stage.

[Engineering profile](https://github.com/jorgescu)
