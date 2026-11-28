"""T4c: a tax fact must be sound before it may contribute money (§12).

§12 corrupts one source fact at a time and expects a refusal, never a silent posting. The tax
facts had a hole: §8a/tax-word-not-bookable fixes `c_TipoFactor` to `{Tasa, Cuota, Exento}`, yet
any other word with a stated `Importe` was summed into the IVA leg and booked — an
out-of-vocabulary factor treated as an ordinary taxable transfer, which is the one thing
§8/skipped-vs-needs-review forbids.

Three gates live here and they stay separate, because they answer different questions:

* **A, structural** — is the fact shaped like the factor it claims to be? A `Tasa`/`Cuota`
  states `Base`, `TasaOCuota` and `Importe`; an `Exento` states `Base` and nothing else. `Base`
  is required for all three: without it the fact cannot be validated at all.
* **C, arithmetic** — do `Base`, `TasaOCuota` and `Importe` satisfy the SAT technical interval?
* **B, catalog applicability** — does the active `c_TasaOCuota` catalog permit the
  combination? **Deferred**, deliberately: the supplied workbook is a catalog, not the
  validation-rule text, so no test here pins `IVA/Cuota` or `IVA/Tasa/0.04` as postable. Passing
  C never implies B, and the mutation matrix keeps the two apart.

The gates are applied per XML node, and the node matters. `FiscalDocument.impuestos` is the
*comprobante summary* (`Comprobante/Impuestos`), where SAT validates the totals against the sum
of the concept-level facts — a rule this repository has no authoritative text for, so the summary
gets shape only. The `Base × TasaOCuota ↔ Importe` interval belongs to the *concept-level* fact
(`Comprobante/Conceptos/Concepto/Impuestos`) and to the REP's `TrasladoDR`
(`DoctoRelacionado/ImpuestosDR`), and is applied exactly there.

"""

from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from sat_descarga_masiva.contabilidad.journal import ProposedJournalEntry
from sat_descarga_masiva.contabilidad.rules.contract import (
    PostingContext,
    RelatedDocument,
    ReviewRequest,
)
from sat_descarga_masiva.contabilidad.rules.credit_notes import rule_4_6
from sat_descarga_masiva.contabilidad.rules.posting import rule_4_1
from sat_descarga_masiva.contabilidad.rules.reposting import rule_4_5a
from sat_descarga_masiva.domain.enums.tax_factor import TipoFactor
from sat_descarga_masiva.domain.model.fiscal_document import FiscalDocument
from sat_descarga_masiva.domain.model.perspective import Perspective
from sat_descarga_masiva.domain.model.raw_cfd import (
    RawCfd,
    RawCfdiRelacionados,
    RawConcepto,
    RawDoctoRelacionado,
    RawImpuestos,
    RawImpuestosDR,
    RawPago,
    RawPagos20,
    RawTraslado,
    RawTrasladoDR,
)
from sat_descarga_masiva.domain.model.review import ReviewFlagType
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.domain.policy.money import MoneyPolicy, NormalizedAmount
from sat_descarga_masiva.domain.policy.sat_tax import (
    importe_in_interval,
    sat_importe_interval,
    source_decimals,
)
from sat_descarga_masiva.fiscal.parse import build_fiscal_document

_CONTRIBUTOR = "AAA010101AAA"
_RECEPTOR = "BBB010101BBB"
_SOURCE_HASH = "a" * 64
_UUID = "123E4567-E89B-12D3-A456-426614174000"
_ORIGINAL = "33333333-3333-3333-3333-333333333333"


def _raw(**overrides: object) -> RawCfd:
    """A coherent MXN PUE income comprobante as *source* facts, so a test can corrupt one."""
    facts: dict[str, object] = {
        "tipo": "I",
        "version": "4.0",
        "moneda": "MXN",
        "tipo_cambio": None,
        "emisor_rfc": _CONTRIBUTOR,
        "receptor_rfc": _RECEPTOR,
        "conceptos": (_concepto(),),
        "impuestos": RawImpuestos(
            traslados=(RawTraslado("002", "Tasa", "0.16", "16.00", "100.00"),),
            total_traslados="16.00",
        ),
        "total": "116.00",
        "uuid": _UUID,
        "subtotal": "100.00",
        "fecha": "2024-01-15T12:00:00+00:00",
        "metodo_pago": "PUE",
    }
    facts.update(overrides)
    return RawCfd(**facts)  # type: ignore[arg-type]


def _concepto(*traslados: RawTraslado) -> RawConcepto:
    """A concept whose own tax facts are what the interval is validated against."""
    impuestos = RawImpuestos(traslados=traslados) if traslados else None
    return RawConcepto("01010101", "1", "100.00", "100.00", None, impuestos)


def _document(**overrides: object) -> FiscalDocument:
    result = build_fiscal_document(_raw(**overrides), _SOURCE_HASH)
    assert result.document is not None
    return result.document


def _context(document: FiscalDocument, *, posted: tuple[str, ...] = ()) -> PostingContext:
    return PostingContext(
        contributor_rfc=Rfc(_CONTRIBUTOR),
        document=document,
        perspective=Perspective.EMITIDO,
        posted_source_uuids=tuple(Uuid(value) for value in posted),
    )


def _refused(proposal: ProposedJournalEntry | ReviewRequest) -> ReviewRequest:
    assert isinstance(proposal, ReviewRequest), proposal
    return proposal


def _posted(proposal: ProposedJournalEntry | ReviewRequest) -> ProposedJournalEntry:
    assert isinstance(proposal, ProposedJournalEntry), proposal
    return proposal


def _flag_types(review: ReviewRequest) -> list[ReviewFlagType]:
    return [flag.flag_type for flag in review.flags]


# --- the interval: the SAT technical rule, not accounting rounding ---------------------


def test_a_written_decimal_count_is_read_and_never_normalized_away() -> None:
    """`Base`'s written scale *is* an input of the SAT rule, so it cannot be normalized."""
    assert [source_decimals(written) for written in ("50", "50.0", "50.00", "50.0000")] == [
        0,
        1,
        2,
        4,
    ]
    assert source_decimals("0.106667") == 6


def test_a_rate_that_lands_on_the_written_grid_opens_the_interval_by_half_an_ulp() -> None:
    """`Base=100.00`, 16 %, Importe 2 dp: SAT admits `15.99 .. 16.01`, not `16.00 .. 16.00`.

    The window is wide because the written `Base` may itself be rounded by half an ulp; an
    equality check would reject documents SAT accepts.
    """
    assert sat_importe_interval(
        base=Decimal("100.00"),
        tasa_o_cuota=Decimal("0.160000"),
        base_decimals=2,
        importe_decimals=2,
    ) == (Decimal("15.99"), Decimal("16.01"))


def test_the_retained_iva_rate_keeps_its_own_window() -> None:
    """`50.00 × 0.106667` is `5.33335`: floor and ceiling still bracket it."""
    assert sat_importe_interval(
        base=Decimal("50.00"),
        tasa_o_cuota=Decimal("0.106667"),
        base_decimals=2,
        importe_decimals=2,
    ) == (Decimal("5.33"), Decimal("5.34"))


def test_a_fractional_result_brackets_to_the_written_importe_scale() -> None:
    """`100.00 × 0.0333333` is `3.33333`, so 2 dp admits `3.33 .. 3.34`."""
    assert sat_importe_interval(
        base=Decimal("100.00"),
        tasa_o_cuota=Decimal("0.0333333"),
        base_decimals=2,
        importe_decimals=2,
    ) == (Decimal("3.33"), Decimal("3.34"))


def test_both_written_scales_participate_in_the_window() -> None:
    """Spell `Base` and `Importe` to 4 dp and the same rate brackets at 4 dp."""
    assert sat_importe_interval(
        base=Decimal("100.0000"),
        tasa_o_cuota=Decimal("0.0333333"),
        base_decimals=4,
        importe_decimals=4,
    ) == (Decimal("3.3333"), Decimal("3.3334"))


def test_the_written_base_precision_widens_the_window() -> None:
    """The same amount written finer is a tighter claim, so the interval moves with it."""
    coarse = sat_importe_interval(
        base=Decimal("100.00"),
        tasa_o_cuota=Decimal("0.0333333"),
        base_decimals=2,
        importe_decimals=4,
    )
    fine = sat_importe_interval(
        base=Decimal("100.0000"),
        tasa_o_cuota=Decimal("0.0333333"),
        base_decimals=4,
        importe_decimals=4,
    )
    assert coarse == (Decimal("3.3331"), Decimal("3.3335"))
    assert fine == (Decimal("3.3333"), Decimal("3.3334"))


def test_the_interval_is_inclusive_at_both_bounds_and_closed_outside() -> None:
    """A stated `Importe` on either bound is accepted; one ulp beyond is not."""
    window = {
        "base": Decimal("100.00"),
        "tasa_o_cuota": Decimal("0.160000"),
        "base_decimals": 2,
        "importe_decimals": 2,
    }
    assert importe_in_interval(Decimal("15.99"), **window)
    assert importe_in_interval(Decimal("16.00"), **window)
    assert importe_in_interval(Decimal("16.01"), **window)
    assert not importe_in_interval(Decimal("15.98"), **window)
    assert not importe_in_interval(Decimal("16.02"), **window)


def test_the_interval_answers_with_decimals_never_floats() -> None:
    """The whole rule is `Decimal`: a float anywhere would put money at the mercy of binary."""
    lower, upper = sat_importe_interval(
        base=Decimal("100.00"),
        tasa_o_cuota=Decimal("0.160000"),
        base_decimals=2,
        importe_decimals=2,
    )
    assert type(lower) is Decimal and type(upper) is Decimal


def test_the_accounting_policy_is_not_what_validates_a_source_tax_fact() -> None:
    """`MoneyPolicy`'s half-up equality would reject `16.01`, which the interval accepts."""
    normalized = MoneyPolicy().normalize("16.01", "MXN")
    assert normalized.amount == Decimal("16.01")
    assert importe_in_interval(
        normalized.amount,
        base=Decimal("100.00"),
        tasa_o_cuota=Decimal("0.160000"),
        base_decimals=2,
        importe_decimals=2,
    )


# --- the vocabulary (§8a/tax-word-not-bookable)
# ---------------------------------------------------------


def test_the_factor_vocabulary_is_exactly_the_three_catalog_words() -> None:
    """§8a/tax-word-not-bookable: `Tasa`, `Cuota`, `Exento` — and the values are the source
    words."""
    assert {factor.value for factor in TipoFactor} == {"Tasa", "Cuota", "Exento"}


@pytest.mark.parametrize("word", ("Tasa", "Cuota", "Exento"))
def test_a_catalog_word_reads_back_as_itself(word: str) -> None:
    assert TipoFactor.of(word) is TipoFactor(word)


@pytest.mark.parametrize("word", ("XYZ", "tasa", "", " Tasa", "Exento "))
def test_an_out_of_vocabulary_word_is_no_factor_rather_than_a_guess(word: str) -> None:
    """Compared as sourced: no case-folding, no trimming, no second chance."""
    assert TipoFactor.of(word) is None


# --- Gate A on the comprobante summary: shape only, never the interval ----------------
#
# `FiscalDocument.impuestos` is `Comprobante/Impuestos`, the summary. SAT validates that node
# against the rounded sum of the concept-level facts, a rule this repository has no
# authoritative text for, so an `Importe` here is checked for shape and nothing else.


def test_an_out_of_vocabulary_factor_on_the_summary_is_never_posted() -> None:
    """The hole D1 named: `XYZ` with an `Importe` was summed and booked like a taxable rate."""
    document = _document(
        impuestos=RawImpuestos(
            traslados=(RawTraslado("002", "XYZ", "0.16", "16.00", "100.00"),),
            total_traslados="16.00",
        )
    )
    refusal = _refused(rule_4_1(_context(document)))
    assert _flag_types(refusal) == [ReviewFlagType.UNSUPPORTED_RULE]


def test_a_taxable_factor_states_base_its_rate_and_its_amount() -> None:
    """Half a tax fact is not a tax fact: the rule cannot validate or compute from it."""
    missing_base = _document(
        impuestos=RawImpuestos(traslados=(RawTraslado("002", "Tasa", "0.16", "16.00"),))
    )
    missing_rate = _document(
        impuestos=RawImpuestos(traslados=(RawTraslado("002", "Tasa", None, "16.00", "100.00"),))
    )
    missing_importe = _document(
        impuestos=RawImpuestos(traslados=(RawTraslado("002", "Tasa", "0.16", None, "100.00"),))
    )
    for document in (missing_base, missing_rate, missing_importe):
        refusal = _refused(rule_4_1(_context(document)))
        assert _flag_types(refusal) == [ReviewFlagType.MISSING_SOURCE_FIELD]


def test_a_quota_factor_is_held_to_the_same_shape() -> None:
    """`Cuota` states an amount per unit of measure; it still needs all three facts."""
    document = _document(
        impuestos=RawImpuestos(traslados=(RawTraslado("002", "Cuota", "2.50", "2.50"),))
    )
    refusal = _refused(rule_4_1(_context(document)))
    assert _flag_types(refusal) == [ReviewFlagType.MISSING_SOURCE_FIELD]


def test_an_exempt_factor_states_its_base_and_no_amount() -> None:
    """`Exento` is a fact about the base: nothing was charged, so nothing is booked."""
    document = _document(
        impuestos=RawImpuestos(traslados=(RawTraslado("002", "Exento", None, None, "100.00"),)),
        total="100.00",
    )
    entry = _posted(rule_4_1(_context(document)))
    assert [line.line_key for line in entry.lines] == ["clearing", "base"]


def test_an_exempt_factor_without_a_base_is_not_a_fact() -> None:
    """`Base` is required for every factor; an exempt transfer still names what it exempts."""
    document = _document(
        impuestos=RawImpuestos(traslados=(RawTraslado("002", "Exento", None, None),))
    )
    refusal = _refused(rule_4_1(_context(document)))
    assert _flag_types(refusal) == [ReviewFlagType.MISSING_SOURCE_FIELD]


@pytest.mark.parametrize(
    "traslado",
    (
        RawTraslado("002", "Exento", "0.16", None, "100.00"),
        RawTraslado("002", "Exento", None, "16.00", "100.00"),
    ),
)
def test_an_exempt_factor_carrying_a_rate_or_an_amount_contradicts_itself(
    traslado: RawTraslado,
) -> None:
    """Exempt *and* taxed is not a fact a rule may pick a side of."""
    document = _document(impuestos=RawImpuestos(traslados=(traslado,)), total="100.00")
    refusal = _refused(rule_4_1(_context(document)))
    assert _flag_types(refusal) == [ReviewFlagType.INVALID_AMOUNT]


def test_a_zero_rate_stays_a_rate() -> None:
    """0 % is a taxable rate with a zero amount — distinct from `Exento`, and still shaped."""
    document = _document(
        impuestos=RawImpuestos(
            traslados=(RawTraslado("002", "Tasa", "0.000000", "0.00", "100.00"),)
        ),
        total="100.00",
    )
    entry = _posted(rule_4_1(_context(document)))
    assert [line.line_key for line in entry.lines] == ["clearing", "base"]


@pytest.mark.parametrize("base", ("NaN", "Infinity", "-Infinity", "-100.00", "0.00"))
def test_a_base_that_cannot_be_a_base_is_reviewed_before_it_is_compared(base: str) -> None:
    """A non-finite or non-positive base poisons every comparison downstream (§12)."""
    document = _document(
        impuestos=RawImpuestos(traslados=(RawTraslado("002", "Tasa", "0.16", "16.00", base),))
    )
    refusal = _refused(rule_4_1(_context(document)))
    assert _flag_types(refusal) == [ReviewFlagType.INVALID_AMOUNT]


# --- Gate C on the concept-level fact: the interval lives here ------------------------


def test_a_concept_whose_importe_brackets_its_base_and_rate_posts() -> None:
    """The golden shape: `100.00 × 0.160000 = 16.00` sits inside `15.99 .. 16.01`."""
    document = _document(
        conceptos=(_concepto(RawTraslado("002", "Tasa", "0.160000", "16.00", "100.00")),)
    )
    entry = _posted(rule_4_1(_context(document)))
    assert [line.line_key for line in entry.lines] == ["clearing", "base", "iva"]


def test_a_concept_importe_on_the_lower_bound_of_the_interval_posts() -> None:
    """`15.99` is what half-ulp of a 2-dp base allows at 16 %: the bound is inclusive."""
    document = _document(
        conceptos=(_concepto(RawTraslado("002", "Tasa", "0.160000", "15.99", "100.00")),)
    )
    entry = _posted(rule_4_1(_context(document)))
    assert entry.is_balanced()


def test_a_concept_importe_on_the_upper_bound_of_the_interval_posts() -> None:
    """`16.01` is the other end, and equally admissible."""
    document = _document(
        conceptos=(_concepto(RawTraslado("002", "Tasa", "0.160000", "16.01", "100.00")),)
    )
    entry = _posted(rule_4_1(_context(document)))
    assert entry.is_balanced()


@pytest.mark.parametrize("importe", ("15.98", "16.02"))
def test_a_concept_importe_outside_the_interval_is_never_summed(importe: str) -> None:
    """D2: an `Importe` that cannot follow from its own base and rate is not money to book."""
    document = _document(
        conceptos=(_concepto(RawTraslado("002", "Tasa", "0.160000", importe, "100.00")),)
    )
    refusal = _refused(rule_4_1(_context(document)))
    assert _flag_types(refusal) == [ReviewFlagType.INVALID_AMOUNT]


def test_a_rate_contradicting_its_own_importe_is_never_summed() -> None:
    """`0.08` on `100.00` cannot produce `16.00`, though the summary arithmetic never noticed."""
    document = _document(
        conceptos=(_concepto(RawTraslado("002", "Tasa", "0.08", "16.00", "100.00")),)
    )
    refusal = _refused(rule_4_1(_context(document)))
    assert _flag_types(refusal) == [ReviewFlagType.INVALID_AMOUNT]


def test_an_out_of_vocabulary_factor_on_a_concept_is_never_posted() -> None:
    """The same vocabulary gate applies to the node the interval validates."""
    document = _document(
        conceptos=(_concepto(RawTraslado("002", "XYZ", "0.16", "16.00", "100.00")),)
    )
    refusal = _refused(rule_4_1(_context(document)))
    assert _flag_types(refusal) == [ReviewFlagType.UNSUPPORTED_RULE]


def test_an_exempt_concept_carries_its_base_and_no_amount() -> None:
    """Exempt at the concept level: a base to validate, and nothing to bracket."""
    document = _document(
        conceptos=(_concepto(RawTraslado("002", "Exento", None, None, "100.00")),),
        impuestos=RawImpuestos(traslados=(RawTraslado("002", "Exento", None, None, "100.00"),)),
        total="100.00",
    )
    entry = _posted(rule_4_1(_context(document)))
    assert [line.line_key for line in entry.lines] == ["clearing", "base"]


def test_a_concept_that_states_no_taxes_is_not_validated_against_nothing() -> None:
    """`ObjetoImp=01`: no concept-level fact, so there is no interval to satisfy."""
    document = _document(
        impuestos=RawImpuestos(traslados=(RawTraslado("002", "Exento", None, None, "100.00"),)),
        total="100.00",
    )
    entry = _posted(rule_4_1(_context(document)))
    assert document.conceptos[0].impuestos is None
    assert [line.line_key for line in entry.lines] == ["clearing", "base"]


# --- the REP states the same three facts, so it gets the same gates -------------------


def _rep(traslado_dr: RawTrasladoDR) -> FiscalDocument:
    """A REP whose one related document carries the transfer under test (§8/rep-4-5)."""
    raw = RawCfd(
        tipo="P",
        version="4.0",
        moneda="XXX",
        tipo_cambio=None,
        emisor_rfc=_CONTRIBUTOR,
        receptor_rfc=_RECEPTOR,
        conceptos=(RawConcepto("84111506", "1", "0", "0", None),),
        impuestos=RawImpuestos(),
        total="0",
        uuid=_UUID,
        subtotal="0",
        fecha="2024-01-15T12:00:00+00:00",
        pagos=RawPagos20(
            version="2.0",
            pagos=(
                RawPago(
                    fecha_pago="2024-02-10T10:30:00+00:00",
                    forma_de_pago_p="03",
                    moneda_p="MXN",
                    monto="116.00",
                    doctos_relacionados=(
                        RawDoctoRelacionado(
                            id_documento=_ORIGINAL,
                            moneda_dr="MXN",
                            num_parcialidad="1",
                            imp_saldo_ant="116.00",
                            imp_pagado="116.00",
                            imp_saldo_insoluto="0.00",
                            objeto_imp_dr="02",
                            impuestos_dr=RawImpuestosDR(traslados_dr=(traslado_dr,)),
                        ),
                    ),
                ),
            ),
        ),
    )
    result = build_fiscal_document(raw, _SOURCE_HASH)
    assert result.document is not None
    return result.document


def test_a_rep_traslado_whose_importe_brackets_its_base_and_rate_posts() -> None:
    """`100.00 × 0.160000 = 16.00` inside `15.99 .. 16.01`, the REP's own golden shape."""
    document = _rep(RawTrasladoDR("100.00", "002", "Tasa", "0.16", "16.00"))
    proposal = _posted(rule_4_5a(_context(document, posted=(_ORIGINAL,))))
    assert proposal.is_balanced()


def test_an_out_of_vocabulary_factor_on_a_rep_traslado_is_refused() -> None:
    """The D1 hole existed on both readers; the REP side is not exempt."""
    document = _rep(RawTrasladoDR("100.00", "002", "XYZ", "0.16", "16.00"))
    refusal = _refused(rule_4_5a(_context(document, posted=(_ORIGINAL,))))
    assert ReviewFlagType.UNSUPPORTED_RULE in _flag_types(refusal)


@pytest.mark.parametrize("importe", ("15.98", "16.02"))
def test_a_rep_traslado_importe_outside_the_interval_is_refused(importe: str) -> None:
    """Same interval, same reader contract: an impossible `ImporteDR` is not money."""
    document = _rep(RawTrasladoDR("100.00", "002", "Tasa", "0.16", importe))
    refusal = _refused(rule_4_5a(_context(document, posted=(_ORIGINAL,))))
    assert ReviewFlagType.INVALID_AMOUNT in _flag_types(refusal)


def test_a_rep_traslado_without_its_rate_is_refused() -> None:
    """`Tasa` with no `TasaOCuotaDR` is half a fact, on either node."""
    document = _rep(RawTrasladoDR("100.00", "002", "Tasa", None, "16.00"))
    refusal = _refused(rule_4_5a(_context(document, posted=(_ORIGINAL,))))
    assert ReviewFlagType.MISSING_SOURCE_FIELD in _flag_types(refusal)


def test_an_exempt_rep_traslado_carries_its_base_and_no_amount() -> None:
    """Exempt is exempt on the REP too: a base, and nothing to contribute."""
    document = _rep(RawTrasladoDR("100.00", "002", "Exento", None, None))
    proposal = _posted(rule_4_5a(_context(document, posted=(_ORIGINAL,))))
    assert proposal.is_balanced()


def test_exempt_and_taxed_at_once_is_refused_on_the_rep_as_well() -> None:
    """The contradiction is the same contradiction, whatever node states it."""
    document = _rep(RawTrasladoDR("100.00", "002", "Exento", None, "16.00"))
    refusal = _refused(rule_4_5a(_context(document, posted=(_ORIGINAL,))))
    assert ReviewFlagType.INVALID_AMOUNT in _flag_types(refusal)


# --- a credit note inherits the gate rather than re-implementing it -------------------


def _credit_note(**overrides: object) -> FiscalDocument:
    """A received credit note whose concept states the tax fact under test."""
    facts: dict[str, object] = {
        "tipo": "E",
        "subtotal": "100.00",
        "descuento": "10.00",
        "total": "104.40",
        "impuestos": RawImpuestos(
            traslados=(RawTraslado("002", "Tasa", "0.16", "14.40", "90.00"),),
            total_traslados="14.40",
        ),
        "cfdi_relacionados": (RawCfdiRelacionados("01", (_ORIGINAL,)),),
    }
    facts.update(overrides)
    return _document(**facts)


def test_a_credit_note_cannot_bypass_the_tax_validation() -> None:
    """4.6–4.9 read the same `base_amounts`, so a corrupt concept fact refuses them too."""
    document = _credit_note(
        conceptos=(_concepto(RawTraslado("002", "Tasa", "0.08", "14.40", "90.00")),)
    )
    context = PostingContext(
        contributor_rfc=Rfc(_CONTRIBUTOR),
        document=document,
        perspective=Perspective.EMITIDO,
        related_documents=(
            RelatedDocument(
                uuid=Uuid(_ORIGINAL),
                tipo_relacion="01",
                metodo_pago="PUE",
                total=NormalizedAmount(Decimal("116.00")),
                posted=True,
            ),
        ),
    )
    refusal = _refused(rule_4_6(context))
    assert _flag_types(refusal) == [ReviewFlagType.INVALID_AMOUNT]


# --- the property: no out-of-vocabulary factor ever reaches an entry -----------------


@settings(deadline=None, max_examples=50)
@given(word=st.text(min_size=0, max_size=8))
def test_no_word_outside_the_catalog_ever_produces_an_entry(word: str) -> None:
    """§8/skipped-vs-needs-review: an unsupported factor is a review reason, and a review has no
    legs."""
    if TipoFactor.of(word) is not None:
        return
    document = _document(
        impuestos=RawImpuestos(traslados=(RawTraslado("002", word, "0.16", "16.00", "100.00"),))
    )
    refusal = _refused(rule_4_1(_context(document)))
    assert ReviewFlagType.UNSUPPORTED_RULE in _flag_types(refusal)
