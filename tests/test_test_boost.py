from __future__ import annotations

import copy

from services.test_boost import (
    STEP_BUCKETS,
    assign_buckets,
    boost_test_list,
    compute_quotas,
    required_counts,
    load_boost_config,
)

STORY = "US-1 Gestione abbonamento"

UI_SPEC = {
    "screens": [
        {
            "screen_id": "S1",
            "name": "Gestisci abbonamento",
            "state": "default",
            "requirement_source_ids": [f"{STORY}.md"],
            "elements": [{"element_type": "titolo", "label": "Titolo gestione"}]
            + [{"element_type": "testo", "label": f"Testo informativo {i}"} for i in range(30)]
            + [
                {"element_type": "cta", "label": "Disattiva abbonamento", "enabled": True},
                {"element_type": "campo", "label": "Importo", "value_or_placeholder": "10 euro"},
            ],
        }
    ],
    "flows": [],
}


def _step(kind: str, action: str, result: str) -> dict:
    return {
        "step_number": 0,
        "step_type": kind,
        "step_name": action[:40],
        "actions_and_data": action,
        "expected_result": result,
    }


def _case(title: str, extra: int, test_type: str = "Funzionale") -> dict:
    steps = [
        _step("Attività Preliminari e/o Precondizioni", "Utente con abbonamento attivo", "Utente pronto"),
        _step("Stato Base", "Applicazione in stato Post-login", "Post-login"),
        _step("Azione", "Navigare alla schermata 'Gestisci abbonamento'", "La schermata 'Gestisci abbonamento' è visualizzata"),
        _step("Verifica interna", "Controllo della schermata", "La schermata 'Gestisci abbonamento' è visualizzata correttamente"),
    ]
    steps += [_step("Azione", f"Azione reale {title} {i}", f"Esito reale {title} {i}") for i in range(extra)]
    if test_type == "Integrato":
        steps.append(_step("Verifica esterna", "Invocazione servizio GET /x", "HTTP 200"))
    for n, s in enumerate(steps, start=1):
        s["step_number"] = n
    return {
        "test_case_title": title,
        "test_case_macro_funzionalita": "Gestione abbonamento",
        "requirement_use_case": STORY,
        "description_notes": "Verifica della gestione abbonamento.",
        "test_type": test_type,
        "steps": steps,
    }


def _reached(count: int) -> list[str]:
    return [b.label for b in STEP_BUCKETS if b.reached(count)]


# ------------------------------------------------------------------ quote


def test_required_counts_are_cumulative_minimums_rounded_up():
    assert required_counts(100) == [15, 40, 25, 20]
    assert required_counts(20) == [3, 8, 5, 4]
    assert required_counts(7) == [2, 3, 2, 2]
    assert required_counts(1) == [1, 1, 1, 1]


def test_quotas_only_ask_for_the_cases_missing_from_the_higher_threshold():
    # a case beyond 25 steps already satisfies the lower thresholds
    assert compute_quotas(100) == [15, 25, 0, 0]
    assert compute_quotas(174) == [27, 43, 0, 0]
    for total in (1, 7, 20, 99, 174, 500):
        assert sum(compute_quotas(total)) == required_counts(total)[1] <= total


def test_assignment_prefers_cases_that_can_reach_the_threshold_with_less_filling():
    counts = [5, 24, 5, 30]
    capacities = [40, 24, 40, 30]
    # threshold 26 (x1) then 21 (x1): 30 reals first; 24 cannot reach 21+... it can (24>=21)
    assigned = assign_buckets(counts, [1, 1], capacities, [26, 21])
    assert assigned == [2, 1, 2, 0]  # 2 = no threshold needed


def test_assignment_skips_cases_that_cannot_reach_the_threshold():
    assigned = assign_buckets([20, 5], [1], [20, 40], [26])
    assert assigned == [1, 0]


# ------------------------------------------------------------------ riempimento


def _run(cases: list[dict]):
    data = {"test_cases": cases}
    original = copy.deepcopy(data)
    report = boost_test_list(data, UI_SPEC, load_boost_config())
    assert data == original  # l'input non viene modificato
    return report


def test_boost_meets_every_threshold_and_keeps_the_standard():
    cases = [_case(f"Caso {i}", extra=i % 4) for i in range(20)]
    cases[0] = _case("Caso integrato", extra=1, test_type="Integrato")
    report = _run(cases)
    assert report.warnings == []
    assert report.met
    assert [b.target for b in report.buckets] == [3, 8, 5, 4]
    assert all(b.actual >= b.target for b in report.buckets)
    for case, info in zip(report.data["test_cases"], report.cases):
        steps = len(case["steps"])
        if info.added:  # riempito fino alla soglia esatta, mai oltre
            assert steps == next(b.minimum for b in STEP_BUCKETS if b.label == info.bucket)
        else:
            assert steps == info.steps_before
        assert [s["step_number"] for s in case["steps"]] == list(range(1, steps + 1))


def test_cases_above_the_thresholds_are_neither_padded_nor_warned():
    cases = [_case(f"Caso {i}", extra=30) for i in range(10)]  # tutti a 34 step
    report = _run(cases)
    assert report.warnings == []
    assert report.met
    assert report.added_steps == 0
    assert all(b.actual == 10 for b in report.buckets)  # 100% oltre ogni soglia


def test_only_the_cases_needed_are_filled():
    report = _run([_case(f"Caso {i}", extra=0) for i in range(10)])
    filled = [info for info in report.cases if info.added]
    assert len(filled) == 4  # 40% a 21 step comprende già il 15% a 26
    assert sorted(info.bucket for info in filled).count("Oltre 25") == 2


def test_real_steps_are_kept_unchanged_and_in_order():
    report = _run([_case(f"Caso {i}", extra=2) for i in range(10)])
    for before, after, info in zip(
        [_case(f"Caso {i}", extra=2) for i in range(10)], report.data["test_cases"], report.cases
    ):
        added = set(info.added_positions)
        real = [
            {k: v for k, v in s.items() if k != "step_number"}
            for s in after["steps"]
            if s["step_number"] not in added
        ]
        assert real == [{k: v for k, v in s.items() if k != "step_number"} for s in before["steps"]]


def test_figma_step_is_always_in_the_big_cases():
    report = _run([_case(f"Caso {i}", extra=1) for i in range(20)])
    for case, info in zip(report.data["test_cases"], report.cases):
        has_figma = "FIN-FIGMA" in info.added
        if info.bucket in ("Oltre 25", "Oltre 20"):
            assert has_figma, info.title
        assert case["steps"][-1]["step_type"] != "Stato Base"


def test_backend_check_only_in_integrated_cases():
    cases = [_case(f"Caso {i}", extra=1) for i in range(9)] + [
        _case("Caso integrato", extra=1, test_type="Integrato")
    ]
    report = _run(cases)
    for case, info in zip(report.data["test_cases"], report.cases):
        if case["test_type"] == "Funzionale":
            assert "FIN-DATI-BE-FE" not in info.added
            assert all(s["step_type"] != "Verifica esterna" for s in case["steps"])


def test_preconditions_go_before_the_base_state():
    report = _run([_case(f"Caso {i}", extra=0) for i in range(10)])
    for case in report.data["test_cases"]:
        types = [s["step_type"] for s in case["steps"]]
        base = types.index("Stato Base")
        assert set(types[:base]) == {"Attività Preliminari e/o Precondizioni"}
        assert "Attività Preliminari e/o Precondizioni" not in types[base + 1 :]


def test_no_step_is_added_twice_in_the_same_case():
    report = _run([_case(f"Caso {i}", extra=0) for i in range(10)])
    for case in report.data["test_cases"]:
        results = [s["expected_result"] for s in case["steps"]]
        assert len(results) == len(set(results))


def test_operation_block_is_inserted_whole_after_its_keyword():
    config = load_boost_config()
    config["operativita"] = [
        {
            "id": "OP-TEST",
            "attivo": True,
            "priorita": 1,
            "parole_chiave": ["Disattiva abbonamento"],
            "escludi_se": [],
            "posizione": "dopo_step",
            "applicabile_se": {},
            "steps": [
                {
                    "step_type": "Verifica interna",
                    "step_name": f"Blocco {i}",
                    "actions_and_data": f"Controllo blocco {i}",
                    "expected_result": f"Esito blocco {i}",
                }
                for i in range(3)
            ],
        }
    ]
    case = _case("Caso operativo", extra=0)
    case["steps"][2]["actions_and_data"] = "Tap sulla CTA 'Disattiva abbonamento'"
    report = boost_test_list({"test_cases": [case]}, UI_SPEC, config)
    steps = report.data["test_cases"][0]["steps"]
    names = [s["step_name"] for s in steps]
    assert names[3:6] == ["Blocco 0", "Blocco 1", "Blocco 2"]
    assert report.cases[0].added[:3] == ["OP-TEST"] * 3


def test_cases_without_material_are_reported():
    case = _case("Caso senza UI", extra=0)
    config = {**load_boost_config(), "steps": load_boost_config()["steps"][:3]}  # pochi modelli
    report = boost_test_list({"test_cases": [case] * 1}, None, config)
    # un solo caso deve superare ogni soglia: con pochi modelli non bastano
    assert report.cases[0].bucket == "Oltre 25"
    assert any("sotto la soglia" in w for w in report.warnings)
    assert not report.met


def test_reached_helper_matches_thresholds():
    assert _reached(5) == []
    assert _reached(6) == ["Oltre 5"]
    assert _reached(26) == ["Oltre 25", "Oltre 20", "Oltre 10", "Oltre 5"]


def test_oneapp_preconditions_keep_their_fixed_order_and_repeated_outcomes():
    # senza UI restano solo precondizioni e chiusura: le precondizioni OneApp entrano tutte
    cases = [_case(f"Caso {i}", extra=14) for i in range(10)]
    report = boost_test_list({"test_cases": cases}, None, load_boost_config())
    order = ["Utente di test", "VPN", "Collegarsi in VPN", "Scaricare build", "Installazione OneApp",
             "Avvio OneApp", "Login utenza", "Onboarding prodotti"]
    full = [c for c, i in zip(report.data["test_cases"], report.cases) if i.added]
    assert full
    for case in full:
        names = [s["step_name"] for s in case["steps"] if s["step_name"] in order]
        assert names == order[: len(names)] and len(names) >= 2  # in ordine fisso (si ferma quando il caso raggiunge la soglia), anche con l'esito "Precondizione soddisfatta" ripetuto


def test_boost_chart_has_a_lane_per_phase_and_the_thresholds():
    from frontend.components.boost_chart import LANE_BOOST, LANE_MODEL, build_boost_chart

    report = _run([_case(f"Caso {i}", extra=i) for i in range(10)])
    option = build_boost_chart(report.to_json())
    assert option is not None
    model, boost = option["series"]
    assert (model["name"], boost["name"]) == (LANE_MODEL, LANE_BOOST)
    assert len(model["data"]) == len(boost["data"]) == 10
    assert [line["xAxis"] for line in model["markLine"]["data"]] == [26, 21, 11, 6]
    assert build_boost_chart({"buckets": []}) is None


def test_exclusive_bands_count_each_case_once():
    report = _run([_case(f"Caso {i}", extra=i) for i in range(10)])
    bands = report.to_json()["fasce_esclusive"]
    assert [b["fascia"] for b in bands] == ["Oltre 25", "21-25", "11-20", "6-10", "Fino a 5"]
    assert sum(b["casi"] for b in bands) == len(report.cases)
    steps = [c.steps_after for c in report.cases]
    assert bands[0]["casi"] == sum(1 for s in steps if s >= 26)
    assert bands[1]["casi"] == sum(1 for s in steps if 21 <= s <= 25)
