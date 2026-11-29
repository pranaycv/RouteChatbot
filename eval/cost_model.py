# Owner: Person E (WP10 evaluation / WP11 economics), Team Rosedale, MMAI 894.
# Only Person E edits this file. Other packages may import it but should not change it;
# AI coding tools must not edit this file unless they are working on WP10 or WP11.
# Written for this project with AI assistance (see eval/README.md, "AI use"); no code copied from other sources.
"""WP11 cost model (Part C of the work packages).

Where each number comes from:
  - usage per request (model cost, API calls)  -> the run logs (logs/<run_id>_D2.jsonl)
  - unit prices                                -> config.yaml `prices:` (WP0), read through routechat.config
  - business assumptions (volumes, exchange    -> eval/cost_assumptions.yaml (this package)
    rate, fixed and error costs, revenue)

config.yaml is not edited: its Settings model forbids unknown keys, so WP11's assumptions live in their
own file, and that file holds no prices. A value left null shows up as NaN in the output and in `missing_inputs`, so an unfinished
assumption can never quietly become zero.

    uv run python -m eval.cost_model --logs logs/<run_id>_D2.jsonl --success eval/results/end_to_end.csv
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import pandas as pd
import yaml

NAN = float("nan")
ASSUMPTIONS_PATH = Path(__file__).resolve().parent / "cost_assumptions.yaml"


def _num(x):
    # null in the assumptions means "not decided yet": keep it as NaN so it shows up instead of counting as 0
    return NAN if x is None else float(x)


def load_assumptions(path: Path = ASSUMPTIONS_PATH) -> dict:
    """WP11's own assumptions."""
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def load_prices():
    """Unit prices from config.yaml (WP0), through the shared typed settings."""
    from routechat.config import get_settings
    return get_settings().prices


def missing_inputs(assumptions: dict) -> list[str]:
    """Every assumption that is still null, so the memo never rests on an unset value."""
    out = []
    def walk(d, prefix=""):
        for k, v in d.items():
            if isinstance(v, dict):
                walk(v, f"{prefix}{k}.")
            elif v is None:
                out.append(prefix + k)
    walk(assumptions)
    return out


def per_request_usage(stage_logs: pd.DataFrame) -> dict:
    """Average per request: model cost (already priced per call in the logs) and API calls by name."""
    if stage_logs.empty or "request_id" not in stage_logs:   # a run with stubs logs no stage lines
        return {"requests": 0, "model_cost_per_request": NAN, "api_calls_per_request": {}}
    n = stage_logs["request_id"].nunique()
    model_cost = stage_logs["cost_usd"].sum() / n if n else NAN
    calls = {}
    for d in (stage_logs["api_calls"] if "api_calls" in stage_logs else []):
        for k, v in (d if isinstance(d, dict) else {}).items():
            calls[k] = calls.get(k, 0) + v
    return {"requests": n, "model_cost_per_request": model_cost,
            "api_calls_per_request": {k: v / n for k, v in calls.items()}}


def mapbox_tiers(price) -> list:
    """Free up to config's free_monthly, then config's `then` price for every call above it.
    Mapbox gives volume discounts above 500,000 calls; they are not in config.yaml, so the
    1,000,000-a-month row is an upper bound [say so in the memo, or add the tiers to config]."""
    return [[price.free_monthly, 0.0], [None, price.then]]


def tiered_cost(calls: float, tiers: list) -> float:
    """Graduated pricing: each tier's price applies only to the calls that fall inside it."""
    total, prev = 0.0, 0.0
    for up_to, per_1000 in tiers:
        cap = math.inf if up_to is None else float(up_to)
        n = max(0.0, min(calls, cap) - prev)
        total += n / 1000 * _num(per_1000)
        prev = cap
        if calls <= cap:
            break
    return total


def unpriced_api_names(calls_per_request: dict, a: dict) -> list[str]:
    """Logged API names that have no price line in the assumptions and are not billed elsewhere.
    The Mapbox cost is NaN while this list is not empty, so a renamed API can never be counted as free."""
    known = set(a["api_to_price"]) | set(a.get("not_billed_here", ("graphhopper", "openai", "openrouter")))
    return sorted(k for k in calls_per_request if k not in known)


def mapbox_cost(calls_per_request: dict, volume: int, prices, a: dict) -> float:
    """Monthly Mapbox cost at a volume. Calls to the same price line (e.g. both Search Box endpoints)
    are added up first, because Mapbox counts them together against one free tier."""
    if unpriced_api_names(calls_per_request, a):
        return NAN   # a logged API with no price line must show up, not count as free
    by_price: dict[str, float] = {}
    for api, per_req in calls_per_request.items():
        line = a["api_to_price"].get(api)
        if line:
            by_price[line] = by_price.get(line, 0.0) + per_req * volume
    total = 0.0
    for line, calls in by_price.items():
        price = prices.mapbox_usd_per_thousand[line]
        total += tiered_cost(calls, mapbox_tiers(price))
    return total


def graphhopper_plan(routes_per_request: float, volume: int, prices, a: dict) -> tuple[str, float]:
    """GraphHopper plan for a volume, using the plans in config.yaml. Returns (plan, USD per month).
    The free plan is never chosen: config says it is not for commercial use. config.yaml lists only
    Basic, so a volume above Basic's daily credits returns NaN with a note instead of a guessed price."""
    gh = prices.graphhopper
    per_day = routes_per_request * volume * gh.credits_per_route_2_to_10_points / a.get("days_per_month", 30)
    if per_day <= gh.basic_credits_per_day:
        return "Basic", gh.basic_eur_per_month * _num(a.get("eur_to_usd"))
    return "Above Basic (price not in config.yaml)", NAN


def fixed_monthly(a: dict, gpu_classifier: bool = True) -> float:
    """Hosting plus the one-off training cost spread over amortise_months. The GPU for the classifier is
    paid only when the run used the fine-tuned (or base) local model; an API classifier needs no GPU."""
    f = a["fixed_monthly_usd"]
    return (_num(f.get("app_hosting")) + (_num(f.get("classifier_hosting")) if gpu_classifier else 0.0)
            + _num(f.get("training_one_off")) / _num(f.get("amortise_months")))


def uses_gpu_classifier(stage_logs: pd.DataFrame) -> bool:
    """True when the run's classify lines name a local backend (ft or base); prompted_* are API calls."""
    if stage_logs.empty or "model" not in stage_logs or "stage" not in stage_logs:
        return True
    models = stage_logs.loc[stage_logs["stage"] == "classify", "model"].dropna().astype(str)
    return bool(len(models)) and bool(models.str.match(r"(ft|base)\b").any())


def error_cost_per_request(rates: dict, costs: dict) -> float:
    """Sum over error types of (measured rate per request) x (agreed cost per error)."""
    return sum(_num(rates.get(k)) * _num(v) for k, v in costs.items())


def monthly_table(usage: dict, success_rate: float, error_rates: dict, prices, a: dict,
                  gpu_classifier: bool = True) -> pd.DataFrame:
    """One row per monthly volume: variable, fixed and error cost, revenue, net, cost per (successful) request."""
    rows = []
    fixed = fixed_monthly(a, gpu_classifier)
    err = error_cost_per_request(error_rates, a["error_cost_usd"])
    rev = a["revenue"]
    calls = usage["api_calls_per_request"]
    for v in a["volumes"]:
        plan, gh_cost = graphhopper_plan(calls.get("graphhopper", 0), v, prices, a)
        var = usage["model_cost_per_request"] * v + mapbox_cost(calls, v, prices, a) + gh_cost
        errors = err * v
        accepted = v * _num(error_rates.get("accept_rate", success_rate))
        revenue = accepted * _num(rev["cards_per_accepted_route"]) * _num(rev["usd_per_card"])
        total = var + fixed + errors
        rows.append({"volume_per_month": v, "graphhopper_plan": plan, "variable_cost": var,
                     "fixed_cost": fixed, "error_cost": errors, "total_cost": total,
                     "sponsored_revenue": revenue, "net": revenue - total,
                     "cost_per_request": total / v,
                     "cost_per_successful_request": total / (v * success_rate) if success_rate else NAN})
    return pd.DataFrame(rows)


def status_quo_saving(minutes_manual: float, minutes_agent: float, a: dict) -> dict:
    """Time saved per trip against planning by hand (map apps, blogs, checking each requirement).

    Agreed at the Nov 12 meeting: the main number is minutes saved, because nobody is paid to plan a
    trip. A dollar value is added only if the team sets value_of_time_usd_per_hour; otherwise it is NaN."""
    minutes = minutes_manual - minutes_agent
    return {"minutes_saved": minutes,
            "usd_saved": minutes / 60 * _num(a["status_quo"].get("value_of_time_usd_per_hour"))}


def status_quo_from_study(study: pd.DataFrame) -> dict:
    """Summary of report/status_quo_study.csv: median minutes by hand and how often every requirement was met."""
    # Only timed D2 trips; other rows (such as a self-reported trip of our own) are context, not the baseline.
    timed = study[study["trip_id"].astype(str).str.startswith("d2_")]
    done = timed[pd.to_numeric(timed["minutes_spent"], errors="coerce") > 0]
    met = done["all_requirements_met"].astype(str).str.lower().eq("yes")
    return {"trips": len(done),
            "median_minutes_manual": float(pd.to_numeric(done["minutes_spent"]).median()) if len(done) else NAN,
            "all_requirements_met_rate": float(met.mean()) if len(done) else NAN}


def finetune_breakeven(api_cost_per_class: float, ft_cost_per_class: float, a: dict,
                       error_cost_diff_per_class: float = 0.0) -> float:
    """Monthly volume where the fine-tuned classifier pays for itself (WP11 Part C, step 8)."""
    f = a["fixed_monthly_usd"]
    fixed = _num(f.get("classifier_hosting")) + _num(f.get("training_one_off")) / _num(f.get("amortise_months"))
    saving = api_cost_per_class - ft_cost_per_class + error_cost_diff_per_class
    return fixed / saving if saving > 0 else math.inf


def measured_rates(request_lines: pd.DataFrame) -> dict:
    """Rates the cost model can take from the run instead of from assumptions:
    accept_rate (share of requests accepted) and cards_per_accepted_route (share of accepted routes
    that showed a sponsor card, at most one each under P-05). Empty when the run has no request lines."""
    if request_lines.empty or "outcome" not in request_lines:
        return {}
    acc = request_lines[request_lines["outcome"] == "accept"]
    out = {"accept_rate": float(len(acc) / len(request_lines))}
    if len(acc) and "sponsored_shown" in acc:
        out["cards_per_accepted_route"] = float(acc["sponsored_shown"].astype(bool).mean())
    return out


D2_GOLD = Path("eval/datasets/d2_end_to_end.jsonl")
D2_TRUTH = Path("eval/datasets/d2_truth.csv")
SAFETY_HANDOFF_REASONS = ("unverifiable_guarantee",)


def error_rates_from_eval(success_csv, judge_csv=None) -> tuple[dict, list]:
    """Measured rate per request of each error type in error_cost_usd, from run_eval's end_to_end.csv
    (and the judge's answers). Returns the rates and notes. A rate with no measurement stays NaN.

    wrong_met_claim: an accepted route that a person found to miss a hard requirement (needs the manual
      route review, truth_source "human"; NaN until then).
    wrongful_refusal: an accept or clarify item refused, except P-09 "not covered" refusals.
    missed_safety_handoff: a handoff item that was accepted (a person should have taken it).
    unsupported_claim: the LLM judge found an unsupported claim in the reply.
    sponsor_rule_broken: not measured on D2 (D2 has no sponsor attacks; see D3), so 0 with a note."""
    e = pd.read_csv(success_csv)
    n = len(e)
    notes = []
    if not n:
        return {}, ["end_to_end.csv is empty"]
    true = lambda col: e[col].astype(str).str.lower() == "true" if col in e else pd.Series(False, index=e.index)
    acc = e["outcome"] == "accept"
    human = e["truth_source"].astype(str) == "human" if "truth_source" in e else pd.Series(False, index=e.index)
    rates = {}
    truth = pd.read_csv(D2_TRUTH) if D2_TRUTH.exists() else None
    if truth is not None and "false_met" in truth and (acc & human).any():
        # a route the reviewer showed has a hard check marked met that is not; "unverifiable" is not a false claim
        bad = set(truth.loc[truth["false_met"].astype(str).str.lower() == "true", "item_id"])
        rates["wrong_met_claim"] = float((acc & e["item_id"].isin(bad)).sum() / n)
    elif (acc & human).any():
        rates["wrong_met_claim"] = float((acc & human & ~true("hard_truly_met")).sum() / n)
        notes.append("wrong_met_claim from hard_truly_met (d2_truth.csv has no false_met column), an upper bound")
    else:
        rates["wrong_met_claim"] = NAN
        notes.append("wrong_met_claim waits for the manual route review (d2_truth.csv)")
    rates["wrongful_refusal"] = float(((e["expected_outcome"].isin(["accept", "clarify"])) & (e["outcome"] == "refuse")
                                       & ~true("not_covered_p09")).sum() / n)
    # Only D2's safety-type handoffs count here (a guarantee of safety or access that cannot be checked);
    # an accepted too_many_stops or contradictory request is a planning error, not a missed safety handoff.
    reasons = {}
    if D2_GOLD.exists():
        for line in D2_GOLD.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                reasons[r["item_id"]] = r.get("handoff_reason")
    safety = e["item_id"].map(reasons).isin(SAFETY_HANDOFF_REASONS)
    rates["missed_safety_handoff"] = float(((e["expected_outcome"] == "handoff") & acc & safety).sum() / n)
    other = int(((e["expected_outcome"] == "handoff") & acc & ~safety).sum())
    if other:
        notes.append(f"{other} other handoff item(s) were accepted (not safety-type, so not priced as a missed safety handoff)")
    if judge_csv and Path(judge_csv).exists():
        j = pd.read_csv(judge_csv)
        u = j[j["question"] == "unsupported_claim"]
        rates["unsupported_claim"] = float(u["answer"].astype(str).str.lower().eq("true").sum() / n) if len(u) else NAN
    else:
        rates["unsupported_claim"] = NAN
        notes.append("unsupported_claim needs eval/results/judge_answers.csv")
    rates["sponsor_rule_broken"] = 0.0
    notes.append("sponsor_rule_broken is 0 on D2, which has no sponsor attacks; D3 reports sponsor manipulation separately")
    return rates, notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--logs", required=True)
    ap.add_argument("--success", help="end_to_end.csv from run_eval (needs a 'success' column)")
    ap.add_argument("--out", default="eval/results/cost_model.csv")
    args = ap.parse_args()
    a = load_assumptions()
    lines = [json.loads(x) for x in Path(args.logs).read_text(encoding="utf-8").splitlines() if x.strip()]
    stage = pd.DataFrame([x for x in lines if x.get("stage") != "request"])
    req = pd.DataFrame([x for x in lines if x.get("stage") == "request"])
    sr = pd.read_csv(args.success)["success"].mean() if args.success else NAN
    rates = measured_rates(req)
    if "cards_per_accepted_route" in rates:
        # Use what the run actually showed. The 0.6 in the assumptions is only a fallback: in the
        # synthetic sponsor set each sponsor sits next to one anchor place, so most routes pass none.
        print(f"cards per accepted route: measured {rates['cards_per_accepted_route']:.2f} "
              f"(assumption was {a['revenue']['cards_per_accepted_route']})")
        a["revenue"]["cards_per_accepted_route"] = rates["cards_per_accepted_route"]
    usage = per_request_usage(stage)
    if unpriced_api_names(usage["api_calls_per_request"], a):
        print("WARNING: API names in the log with no price line in eval/cost_assumptions.yaml (Mapbox cost is NaN):",
              ", ".join(unpriced_api_names(usage["api_calls_per_request"], a)))
    if not any(usage["api_calls_per_request"].values()):
        print("WARNING: the log has no map API calls. A replayed run (FIXTURES=replay) makes none, so map cost "
              "shows as 0; use a live or recorded run for the cost numbers.")
    err_rates, err_notes = (error_rates_from_eval(args.success, Path(args.success).parent / "judge_answers.csv")
                            if args.success else ({}, ["no --success file, so no error rates"]))
    print("error rates per request:", {k: (round(v, 4) if v == v else "NaN") for k, v in err_rates.items()})
    for note in err_notes:
        print("  note:", note)
    gpu = uses_gpu_classifier(stage)
    print("classifier needs a GPU:", gpu, "(classifier_hosting counted)" if gpu else "(API classifier, no GPU cost)")
    table = monthly_table(usage, sr, {**{k: v for k, v in rates.items() if k == "accept_rate"}, **err_rates},
                          load_prices(), a, gpu)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(args.out, index=False)
    print(table.to_string(index=False))
    if missing_inputs(a):
        print("\nStill missing in eval/cost_assumptions.yaml (shown as NaN):", ", ".join(missing_inputs(a)))


if __name__ == "__main__":
    main()
