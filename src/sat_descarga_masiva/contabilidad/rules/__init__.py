"""Rules 4.x — pure functions that propose; the validator decides (§8/posting-eligibility-gate).

``contract`` holds what a rule reads (`PostingContext`) and the only three answers it may give
(`ProposedJournalEntry`, `Skip`, or `ReviewRequest`); ``scope`` holds
§8/skipped-vs-needs-review's exhaustive ``SKIPPED`` set; ``drafts`` holds
§8a/payroll-withholding-drafts's zero-line ``NEEDS_REVIEW`` drafts (the ``N``/``R`` **emitido**
cases); and ``posting`` holds the posting rules of §8's table plus the selector that picks
between them (`propose`). The rules arrive one at a time, each with golden and mutation tests
(§12).

Conventions every rule follows:

- a rule is **role-typed**: it names `AccountRole`s, never account numbers — turning a
  role into an account is the versioned mapping's job (§8/classification-account-role,
  §8a/mapping-config);
- a rule **cannot** assign a posting state: ``POSTED`` is not in this package's
  vocabulary, because the `PostingEligibilityValidator` owns that word
  (§8/posting-eligibility-gate);
- amounts are `Decimal` through `MoneyPolicy` (§4/§12), and a proposal balances
  (Debe == Haber) before it leaves the rule — the gate is checked again before commit;
- ``rule_id`` is the §8 number (``4.1``…``4.15``) and already encodes the perspective,
  so no entry carries a separate perspective field (§8/idempotency-fingerprint);
- ``rule_version`` changes only when a rule's decision changes: it is part of the posting
  fingerprint, so a historical entry stays explainable years later (§8/idempotency-fingerprint).

"""
