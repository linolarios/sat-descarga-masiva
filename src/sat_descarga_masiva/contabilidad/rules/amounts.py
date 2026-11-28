"""What every comprobante rule shares: its amounts, and why they cannot be booked (§8).

Two rule modules book two families of §8 row — `posting.py` the `I` rows (4.1–4.4) and
`credit_notes.py` the credit-note rows (4.6–4.9) — and both start from the same arithmetic: `base
= SubTotal − Descuento` under M3's `discount_policy = net` (§8a/discount-policy-net), one IVA leg
however many `002` traslados contribute to it, and `Total == base + IVA` as the gate that makes
the proposed entry balance. §8/rule-contract's preconditions are shared for the same reason: an
absent `SubTotal`/`Total`, an unreadable traslado, a retención or a non-IVA impuesto mean the
same thing whichever row asked, and a refusal must never be reworded per family.

This module is therefore **not** a second rule engine. It holds no row, no registry and no
`claims`: it is the arithmetic and the refusal vocabulary, extracted so that neither rule module
imports the other — `posting.py` appends `credit_notes.py`'s rows to the one registry, and the
rows themselves may not depend on the module that appends them. Nothing here reads a mapping, a
ledger or a clock: a rule stays the pure function of its `PostingContext` that makes it
replayable.

The legs' structural keys travel with the arithmetic: §8/idempotency-fingerprint keys a leg by
them, so every rule in the family names the same legs (a money leg, a base, one IVA line) with
the same words, and a re-keyed leg cannot silently pass for a new fact.

"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation

from sat_descarga_masiva.contabilidad.classification import ClassificationRefusalKind
from sat_descarga_masiva.contabilidad.rules.contract import (
    _PRECONDITION_DETAIL,
    EntryKey,
    PostingContext,
    ReviewRequest,
    _flag,
    _recordability_flags,
    _review,
)
from sat_descarga_masiva.domain.enums.comprobante import TipoComprobante
from sat_descarga_masiva.domain.enums.tax_factor import TipoFactor
from sat_descarga_masiva.domain.model.fiscal_document import FiscalDocument, Traslado
from sat_descarga_masiva.domain.model.review import ReviewFlag, ReviewFlagType
from sat_descarga_masiva.domain.model.value_objects import Uuid
from sat_descarga_masiva.domain.policy.money import NormalizedAmount
from sat_descarga_masiva.domain.policy.sat_tax import importe_in_interval, source_decimals

#: One of §8's payment methods, as the CFDI writes it (`MetodoPago`). Never normalized: §8/rule-4-1
#: and §8/rule-4-2 are chosen by this exact word, so a document that does not carry one is reviewed.
METODO_PUE = "PUE"
METODO_PPD = "PPD"

#: `c_Impuesto` for IVA — the only traslado these rules book (§8/rules-4-1-to-4-4).
IVA_IMPUESTO = "002"

#: The legs' structural keys: §8/rules-4-1-to-4-4 name one money leg (the clearing account, a
#: receivable or a payable), one base and one IVA line, whatever the rates.
#: §8/idempotency-fingerprint keys each leg
#: by these, so they stay structural — `ASSUMED_PUE` is evidence about the entry
#: (`AccountingAssumption`) and never appears here.
CLEARING_KEY = "clearing"
BASE_KEY = "base"
IVA_KEY = "iva"
TOTAL_KEY = "total"

#: Why a document that does not classify to one postable role is reviewed, as
#: §8/posting-state-vs-review-state flag types.
#: The refusal's ``kind`` is the machine-readable bit, so this map is total over
#: `ClassificationRefusalKind` and a reworded ``detail`` can never change a decision.
REFUSAL_FLAGS: Mapping[ClassificationRefusalKind, ReviewFlagType] = {
    ClassificationRefusalKind.MISSING_CLAVE_PROD_SERV: ReviewFlagType.MISSING_SOURCE_FIELD,
    ClassificationRefusalKind.UNCLASSIFIED_PRODUCT: ReviewFlagType.UNMAPPED_ACCOUNT,
    ClassificationRefusalKind.CAPITAL_GOODS: ReviewFlagType.UNSUPPORTED_RULE,
    ClassificationRefusalKind.MIXED_CATEGORIES: ReviewFlagType.UNSUPPORTED_RULE,
}


@dataclass(frozen=True)
class BaseAmounts:
    """The three amounts §8/base-subtotal-minus-discount + §8/rule-4-1 + §8/rule-4-2 + §8/rule-4-3 +
    §8/rule-4-4 book, once the document is proven to carry them.

    ``source_uuid``/``entry_date`` travel with them because they are what the posting is keyed
    and dated by (§8/idempotency-fingerprint, §8a/fiscal-document-fecha): proving they exist is
    part of the same precondition check, and handing them over narrowed is what stops a rule from
    inventing either.

    """

    source_uuid: Uuid
    entry_date: date
    base: NormalizedAmount
    iva: NormalizedAmount
    total: NormalizedAmount


def base_amounts(  # noqa: PLR0911 (each gate is a distinct §8/rule-contract precondition)
    request: PostingContext, row: EntryKey
) -> BaseAmounts | ReviewRequest:
    """§8/rule-contract's preconditions: what `base`, `IVA` and `Total` come from, or why they
    cannot.

    ``row`` is only carried so a refusal can be keyed by the rule that made it.

    """
    document = request.document
    entry_date, source_uuid = document.fecha, document.source_uuid
    if entry_date is None or source_uuid is None:
        return _review(
            request,
            row,
            flags=_recordability_flags(document),
            detail="the document cannot be dated or keyed, so no entry can record it",
        )

    unbookable = unbookable_tax(document)
    if unbookable is not None:
        return _review(request, row, flags=(unbookable,), detail=_PRECONDITION_DETAIL)

    concept_refusals = concept_tax_refusals(document)
    if concept_refusals:
        return _review(request, row, flags=concept_refusals, detail=_PRECONDITION_DETAIL)

    base = net_base(document)
    total = document.total
    if base is None or total is None:
        return _review(
            request,
            row,
            flags=(
                _flag(
                    ReviewFlagType.MISSING_SOURCE_FIELD,
                    "SubTotal/Total are absent: the entry's base and its total come from them",
                ),
            ),
            detail=_PRECONDITION_DETAIL,
        )

    flags: list[ReviewFlag] = []
    iva = iva_traslado(document, flags)
    if flags:
        return _review(request, row, flags=tuple(flags), detail=_PRECONDITION_DETAIL)

    refusals = amount_refusals(base, iva, total)
    if refusals:
        return _review(request, row, flags=refusals, detail=_PRECONDITION_DETAIL)

    return BaseAmounts(
        source_uuid=source_uuid, entry_date=entry_date, base=base, iva=iva, total=total
    )


def net_base(document: FiscalDocument) -> NormalizedAmount | None:
    """§8/base-subtotal-minus-discount + §8/discounts + §8a/discount-policy-net: `base = SubTotal −
    Descuento` under M3's `discount_policy = net`.

    ``None`` when the source carries no ``SubTotal`` (an unnormalized currency nulls it, M2) —
    the caller reviews instead of treating a missing base as zero, which would credit revenue
    that the document does not state.

    """
    if document.subtotal is None:
        return None
    descuento = document.descuento.amount if document.descuento is not None else Decimal("0")
    return NormalizedAmount(document.subtotal.amount - descuento)


def iva_traslado(document: FiscalDocument, flags: list[ReviewFlag]) -> NormalizedAmount:
    """The document's own IVA traslados, summed into the one leg §8/rules-4-1-to-4-4 names.

    Every traslado is validated *before* it contributes money: a fact whose factor or shape
    cannot be believed appends its reason to ``flags`` and contributes nothing, and the caller
    refuses. An exempt traslado is a valid fact that moves no amount.

    This is the **summary** node (`Comprobante/Impuestos`), where SAT's rule relates the totals
    to the sum of the concept-level facts — a rule this repository has no authoritative text
    for. So the summary is held to shape only (``arithmetic=False``); the
    `Base × TasaOCuota ↔ Importe` interval is applied on the concept node, where it belongs
    (:func:`concept_tax_refusals`), and on the REP's `TrasladoDR`.
    """
    total = Decimal("0")
    for traslado in document.impuestos.traslados:
        refusal = tax_fact_refusal(_summary_fact(traslado), arithmetic=False)
        if refusal is not None:
            flags.append(refusal)
            continue
        if traslado.importe is not None:
            total += traslado.importe.amount
    return NormalizedAmount(total)


@dataclass(frozen=True)
class TaxFact:
    """One source tax fact as validation reads it — the fields, not the accounting.

    ``label`` names the fact in a reason, so both readers (the comprobante's traslados and the
    REP's `TrasladoDR`) share one predicate without either inventing its own sentence. The two
    source *texts* travel because the SAT interval is derived from how many decimals the source
    wrote, which no `NormalizedAmount` can answer.
    """

    label: str
    tipo_factor: str
    tasa_o_cuota: Decimal | None
    importe: NormalizedAmount | None
    base_text: str | None
    importe_text: str | None


def _summary_fact(traslado: Traslado) -> TaxFact:
    return TaxFact(
        label=f"IVA traslado ({traslado.tipo_factor})",
        tipo_factor=traslado.tipo_factor,
        tasa_o_cuota=traslado.tasa_o_cuota,
        importe=traslado.importe,
        base_text=traslado.base_text,
        importe_text=traslado.importe_text,
    )


def _concept_fact(traslado: Traslado) -> TaxFact:
    return replace(
        _summary_fact(traslado), label=f"IVA traslado of a concept ({traslado.tipo_factor})"
    )


def _decimal_text(text: str | None) -> Decimal | None:
    """The source text as a `Decimal`, or `None` when it is not a number at all."""
    if text is None:
        return None
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return None


def tax_fact_refusal(  # noqa: PLR0911 (each gate is a distinct source-fact precondition)
    fact: TaxFact, *, arithmetic: bool
) -> ReviewFlag | None:
    """Why a source tax fact cannot be believed, or `None` when it can (§8/skipped-vs-needs-review,
    §12).

    Two gates stay separate because they answer different questions: **shape** is whether the
    fact is formed like the factor it claims to be, and **arithmetic** is whether its three
    numbers satisfy the SAT interval. ``arithmetic`` is off for the comprobante summary, whose
    own SAT rule is an aggregation this repository cannot yet state.

    Catalog applicability — whether a combination of impuesto, factor and rate is fiscally
    permitted, and from when — is *not* decided here. It needs the versioned `c_TasaOCuota`
    catalog's applicability and effective-date semantics, which remain unresolved, so recognising
    a factor never by itself makes a rate bookable.

    """
    factor = TipoFactor.of(fact.tipo_factor)
    if factor is None:
        return _flag(
            ReviewFlagType.UNSUPPORTED_RULE,
            f"{fact.label} states TipoFactor {fact.tipo_factor!r}, which is not one of"
            " §8a/tax-word-not-bookable's {Tasa, Cuota, Exento}: an unrecognised factor is never "
            "booked as though"
            " it were an ordinary taxable transfer",
        )
    if fact.base_text is None:
        return _flag(
            ReviewFlagType.MISSING_SOURCE_FIELD,
            f"{fact.label} states no Base: without it neither the fact's shape nor its"
            " arithmetic can be validated",
        )
    base = _decimal_text(fact.base_text)
    if base is None or not base.is_finite() or base <= 0:
        return _flag(
            ReviewFlagType.INVALID_AMOUNT,
            f"{fact.label} states Base {fact.base_text!r}, which is not a positive finite"
            " amount: no comparison is made against a corrupt operand (§12)",
        )
    if factor is TipoFactor.EXENTO:
        if fact.tasa_o_cuota is not None or fact.importe is not None:
            return _flag(
                ReviewFlagType.INVALID_AMOUNT,
                f"{fact.label} is Exento yet states a TasaOCuota or an Importe: nothing was"
                " charged on that base, so a rate or an amount contradicts the factor",
            )
        return None
    if fact.tasa_o_cuota is None:
        return _flag(
            ReviewFlagType.MISSING_SOURCE_FIELD,
            f"{fact.label} ({factor.value}) states no TasaOCuota: the tax amount cannot follow"
            " from a rate the document does not give",
        )
    if fact.importe is None:
        return _flag(
            ReviewFlagType.MISSING_SOURCE_FIELD,
            f"{fact.label} ({factor.value}) carries no Importe: the tax leg cannot be computed"
            " from it",
        )
    if not fact.tasa_o_cuota.is_finite() or fact.tasa_o_cuota < 0:
        return _flag(
            ReviewFlagType.INVALID_AMOUNT,
            f"{fact.label} states TasaOCuota {fact.tasa_o_cuota}, which is not a non-negative"
            " finite rate (§12)",
        )
    if not fact.importe.amount.is_finite() or fact.importe.amount < 0:
        return _flag(
            ReviewFlagType.INVALID_AMOUNT,
            f"{fact.label} states Importe {fact.importe.amount}, which is not a non-negative"
            " finite amount (§12)",
        )
    if not arithmetic:
        return None
    if fact.importe_text is None:
        return _flag(
            ReviewFlagType.MISSING_SOURCE_FIELD,
            f"{fact.label} states no Importe text: the SAT interval closes on the scale the"
            " source wrote, so the amount cannot be validated without it",
        )
    if not importe_in_interval(
        fact.importe.amount,
        base=base,
        tasa_o_cuota=fact.tasa_o_cuota,
        base_decimals=source_decimals(fact.base_text),
        importe_decimals=source_decimals(fact.importe_text),
    ):
        return _flag(
            ReviewFlagType.INVALID_AMOUNT,
            f"{fact.label} states Importe {fact.importe.amount} on Base {fact.base_text} at"
            f" TasaOCuota {fact.tasa_o_cuota}: outside the interval the SAT technical rule"
            " admits, so the fact's own arithmetic is inconsistent",
        )
    return None


def concept_tax_refusals(document: FiscalDocument) -> tuple[ReviewFlag, ...]:
    """Why a concept-level tax fact cannot be believed (§12, §8a/tax-word-not-bookable).

    `Comprobante/Conceptos/Concepto/Impuestos` is the node SAT validates `Base`, `TasaOCuota`
    and `Importe` against each other, so the interval applies here — and only here, never to
    the header summary. A concept stating no taxes (`ObjetoImp=01`) is not validated against
    nothing: there is no fact, so there is no reason.

    These are *reasons*, not contributions: the IVA leg still comes from the summary, where the
    document states the tax it charges. Validating the concept is how a document whose concepts
    contradict the rate they claim is refused before any of it is booked.
    """
    refusals: list[ReviewFlag] = []
    for concepto in document.conceptos:
        if concepto.impuestos is None:
            continue
        for traslado in concepto.impuestos.traslados:
            refusal = tax_fact_refusal(_concept_fact(traslado), arithmetic=True)
            if refusal is not None:
                refusals.append(refusal)
    return tuple(refusals)


def amount_refusals(
    base: NormalizedAmount, iva: NormalizedAmount, total: NormalizedAmount
) -> tuple[ReviewFlag, ...]:
    """§12 + §8/base-subtotal-minus-discount: the amounts must be usable *and* consistent with the
    document's own total.

    A corrupt amount — non-finite, zero or negative — is never posted (non-finite is checked
    first, because a comparison against ``NaN`` raises rather than answering, and a raise is not
    a review decision either). And with no retenciones and only IVA traslados (§8a's plain shape)
    a consistent CFDI states `Total == base + IVA`; checking it here is also what makes the
    proposed entry balance, so an inconsistent source is a corrupt document, not an entry.

    """
    values = (("base", base), ("IVA", iva), ("Total", total))
    non_finite = [
        f"{name} {value.amount}" for name, value in values if not value.amount.is_finite()
    ]
    if non_finite:
        return (
            _flag(
                ReviewFlagType.INVALID_AMOUNT,
                f"non-finite source amounts: {', '.join(non_finite)}",
            ),
        )
    # The base and the total must move something — a comprobante that sells nothing is not a
    # posting. IVA may legitimately be zero: an exempt document has no tax to book, so it gets
    # no IVA leg at all (§8/rule-4-1 + §8/rule-4-3) rather than a zero leg, which is not a leg.
    if base.amount <= 0 or total.amount <= 0 or iva.amount < 0:
        return (
            _flag(
                ReviewFlagType.INVALID_AMOUNT,
                f"unusable source amounts: base {base.amount}, IVA {iva.amount},"
                f" Total {total.amount}",
            ),
        )
    if total.amount != base.amount + iva.amount:
        return (
            _flag(
                ReviewFlagType.INVALID_AMOUNT,
                f"Total {total.amount} != base {base.amount} + IVA {iva.amount}: the document's"
                " own arithmetic is inconsistent",
            ),
        )
    return ()


def unbookable_tax(document: FiscalDocument) -> ReviewFlag | None:
    """The one tax shape these rules book: IVA traslados and nothing else (§8/rule-4-1 +
    §8/rule-4-4).

    Retenciones and every other impuesto are *not* silently dropped — dropping them would produce
    an entry that does not state what the document says — so the document is reviewed instead,
    with the elements named.

    One shape has a word of its own: a **credit note carrying IVA retenido** is refused with
    `RETENCION_IVA_ADJUSTMENT_REQUIRES_REVIEW` (§8a/credit-note-iva-retenido-review), the
    approved vocabulary for "the treatment of this withholding adjustment cannot be determined",
    whose reason records remittance status as *unknown* — never as remitted or not remitted. The
    routing is scoped to `E` + `002`, so every other retención (4.1–4.5's comprobantes, ISR
    alone, other taxes) keeps this shared `UNSUPPORTED_RULE` refusal and no unrelated rule
    changes word.

    """
    if document.impuestos.retenciones:
        retained_iva = any(
            retencion.impuesto == IVA_IMPUESTO for retencion in document.impuestos.retenciones
        )
        if retained_iva and TipoComprobante.of(document.tipo) is TipoComprobante.EGRESO:
            return _flag(
                ReviewFlagType.RETENCION_IVA_ADJUSTMENT_REQUIRES_REVIEW,
                "the credit note carries IVA retenido (002): the accounting and declaration"
                " treatment of that withholding adjustment is not established, and its"
                " remittance status is unknown (§8a/credit-note-iva-retenido-review)",
            )
        return _flag(
            ReviewFlagType.UNSUPPORTED_RULE,
            "the document carries retenciones, which §8/rules-4-1-to-4-4's entries do not book",
        )
    others = sorted(
        {
            traslado.impuesto
            for traslado in document.impuestos.traslados
            if traslado.impuesto != IVA_IMPUESTO
        }
    )
    if others:
        joined = ", ".join(others)
        return _flag(
            ReviewFlagType.UNSUPPORTED_RULE,
            f"the document carries traslados of impuesto {joined}: "
            "§8/rules-4-1-to-4-4 book IVA only, and a partial entry would misstate "
            "the document",
        )
    return None
