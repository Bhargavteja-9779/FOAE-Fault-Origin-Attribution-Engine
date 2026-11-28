"""Additional analyses for the first revision (reviewer questions).

    python -m ocwd.experiments.revision <task> [<task> ...]

All tasks use the same vehicle-disjoint protocol as the main experiments and
leave the published defaults untouched.  Tasks that need a non-default
feature configuration read it from environment variables at import time
(see ocwd/features.py and ocwd/scenarios.py) and are therefore run as
separate processes by ocwd/run_revision.sh.

Tasks
  robust2 <corpus>      further mis-specification tests: interruption-duration law,
                        temporally clustered (Markov) interruptions, unmeasured
                        mounting gain and resonance, unequal excitation weights
  robust_calib          vehicle-specific calibration of the excitation proxy
                        (run with OCWD_PROXY_WE set to the true engine weight)
  subbuild <tag>        seed-0 datasets (full-bus, sampler, polling, VED 10 trips/vehicle)
                        under the current environment, cached with <tag>
  compare <tag> ...     detection of each sub-build against the nominal sub-build
  dispersion            over-dispersion / autocorrelation of the loss counts and
                        quasi-Poisson / negative-binomial coherence statistics
  window2               window length for the sampling logger and the polling tester
  seeds                 convergence of the results with the number of injection seeds
  manufacturer          leave-manufacturer-out evaluation on the full-bus corpus
  smallfleet            per-vehicle results and uncertainty for the 3-vehicle corpora
  accum_small           evidence accumulation over windows for sampler / polling
  transient             transient (non-persistent) anomalies and the persistence of wear
  ved_subset            the 166 prognosis vehicles versus the whole VED fleet
  overlap               observability law: predicted vs measured fault-event counts
  rcurve                model-derived tool symptoms versus contact resistance
  deep2                 larger, longer-trained deep sequence baselines (full-bus)
"""
from __future__ import annotations

import json
import os
import sys
import time

import numpy as np
import pandas as pd
from joblib import Parallel, delayed
from scipy.stats import spearmanr
from sklearn.metrics import roc_auc_score

from .. import loaders, paths, physics as ph, ved
from ..models import GBM, CoherenceTest, SeqCNN, SeqTransformer
from .build import _passive_session, _poll_session, build
from .evaluate import feature_sets, folds, group_bootstrap
from .extras import stage_metrics
from .robustness import NOMINAL, _dataset

PROP = "Proposed (GBM, all features)"


def _save(name, obj):
    paths.RESULTS.mkdir(parents=True, exist_ok=True)
    with open(paths.RESULTS / f"revision_{name}.json", "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2, default=float)
    print(f"[revision] wrote revision_{name}.json", flush=True)


def _load(c, tag=""):
    return pd.read_parquet(paths.CACHE / f"ds_{c}{tag}.parquet").fillna(0.0).reset_index(drop=True)


def _oof(d, corpus, feats=None, folds_=None):
    feats = feats or feature_sets(corpus)["all"]
    y = (d.cls == 1).astype(int).to_numpy()
    s = np.zeros(len(d))
    for tr, te in (folds_ or folds(d, corpus)):
        m = GBM(feats).fit(d.iloc[tr], y[tr])
        s[te] = m.score(d.iloc[te])
    return s


def _r(x):
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in x.items()}


# ---------------------------------------------------------------------------
# R1.2, R1.3, R3.2, R3.3: further mis-specification of the physical model
# ---------------------------------------------------------------------------
PERTURB2 = {
    "durations exponential": dict(d_dist="exponential"),
    "durations Weibull k=0.5 (heavy tail)": dict(d_dist="weibull05"),
    "durations fixed (no spread)": dict(d_dist="fixed"),
    "duration spread sigma_d=0.5": dict(d_sigma=0.5),
    "duration spread sigma_d=2": dict(d_sigma=2.0),
    "clustered interruptions (Markov chatter)": dict(process="markov"),
    "mounting gain, sd 0.5": dict(mount_sigma=0.5),
    "mounting gain, sd 1.0": dict(mount_sigma=1.0),
    "mounting resonance, gain 1": dict(resonance=1.0),
    "mounting resonance, gain 3": dict(resonance=3.0),
    "weights (0.8, 0.2)": dict(w_engine=0.8, w_road=0.2),
    "weights (0.2, 0.8)": dict(w_engine=0.2, w_road=0.8),
}


def _split(corpus):
    if corpus == "ved":
        T = ved.trips(max_per_vehicle=10, seed=1)
        vehs = sorted({L.vehicle for L in T})
        rng = np.random.default_rng(0)
        test_v = set(rng.choice(vehs, len(vehs) // 2, replace=False))
    else:
        T = [s for s in loaders.all_frame_sessions() if s.vehicle in loaders.FULLBUS_VEHICLES]
        test_v = {"GM-Impala", "Subaru-Forester", "MIRGU-car"}
    return [u for u in T if u.vehicle not in test_v], [u for u in T if u.vehicle in test_v]


def _robust(corpus, perturb, train_p=NOMINAL):
    train_u, test_u = _split(corpus)
    feats = feature_sets(corpus)["all"]
    dtr = _dataset(corpus, train_u, train_p, 10)
    m = GBM(feats).fit(dtr, (dtr.cls == 1).astype(int).to_numpy())
    out = {}
    for name, kw in [("nominal", {})] + list(perturb.items()):
        dte = _dataset(corpus, test_u, ph.with_params(NOMINAL, **kw), 20)
        out[name] = stage_metrics(dte.cls.to_numpy(), dte.stage.to_numpy(), m.score(dte))
        print(f"  [{corpus}] {name:42s}", _r(out[name]), flush=True)
    return out


def robust2(corpus="fullbus"):
    t0 = time.time()
    out = _robust(corpus, PERTURB2)
    _save(f"robust2_{corpus}", {"results": out, "seconds": time.time() - t0})


def robust_calib(corpus="fullbus"):
    """Vehicle-specific calibration of the excitation proxy: the true transfer
    path is engine-dominated (w_e = OCWD_PROXY_WE); compare an uncalibrated
    proxy (published 0.5/0.5, see Table 7) with a proxy using the true weight."""
    we = float(os.environ.get("OCWD_PROXY_WE", 0.5))
    truth = {f"truth w_e={we:g}": dict(w_engine=we, w_road=1 - we)}
    out = _robust(corpus, truth, ph.with_params(NOMINAL, w_engine=we, w_road=1 - we))
    _save(f"robust_calib_we{we:g}" + ("" if corpus == "fullbus" else f"_{corpus}"), {"proxy_we": we, "results": out})


# ---------------------------------------------------------------------------
# Sub-builds under alternative feature configurations (R3.6, R3.7)
# ---------------------------------------------------------------------------
SUB = ("fullbus", "sampler", "poll", "ved")


def subbuild(tag, *corpora):
    for c in (corpora or SUB):
        build(c, seeds=(0,), tag=f"_{tag}", ved_per_vehicle=10)


def compare(*tags):
    res = {}
    for c in SUB:
        if not (paths.CACHE / f"ds_{c}_nom.parquet").exists():
            continue
        res[c] = {}
        for tag in ("nom",) + tags:
            f = paths.CACHE / f"ds_{c}_{tag}.parquet"
            if not f.exists():
                continue
            d = _load(c, f"_{tag}")
            s = _oof(d, c)
            r = stage_metrics(d.cls.to_numpy(), d.stage.to_numpy(), s)
            r["coherence_test_auroc"] = roc_auc_score(
                d.cls == 1, CoherenceTest("coh_z", "excess_frac" if c in ("poll", "ved") else
                                          ("silences_pm" if c == "sampler" else "miss_pm")).score(d))
            for st in (0, 1, 2, 3):
                g = d[(d.cls == (1 if st else 0)) & (d.stage == st)]
                r[f"coh_z_mean_s{st}"] = float(g.coh_z.mean())
            if "n_periodic" in d:
                h = d[d.cls == 0]
                r["n_periodic_per_vehicle"] = h.groupby("vehicle").n_periodic.median().to_dict()
                r["n_ids_per_vehicle"] = h.groupby("vehicle").n_ids.median().to_dict()
            res[c][tag] = r
            print(c, tag, _r({k: v for k, v in r.items() if not isinstance(v, dict)}), flush=True)
    _save("compare_" + "_".join(tags), res)


# ---------------------------------------------------------------------------
# R1.6, R3.3: over-dispersion and serial correlation of the loss counts
# ---------------------------------------------------------------------------
def dispersion():
    from .. import features as F
    assert F.DISPERSION, "run with OCWD_DISPERSION=1"
    res = {}
    for c in ("fullbus", "ved"):
        if not (paths.CACHE / f"ds_{c}_disp.parquet").exists():
            build(c, seeds=(0,), tag="_disp", ved_per_vehicle=10)
        d = _load(c, "_disp")
        loss = "excess_frac" if c == "ved" else "miss_pm"
        r = {"summary": {}}
        for (cls, st), g in d.groupby(["cls", "stage"]):
            nz = g[g.coh_phi != 1.0]
            r["summary"][f"cls{cls}_s{st}"] = {
                "n": int(len(g)), "n_with_losses": int(len(nz)),
                "phi_median": float(nz.coh_phi.median()) if len(nz) else None,
                "phi_q90": float(nz.coh_phi.quantile(0.9)) if len(nz) else None,
                "share_phi_gt_1.5": float((nz.coh_phi > 1.5).mean()) if len(nz) else None,
                "ac1_median": float(nz.coh_ac1.median()) if len(nz) else None,
                "z_median": float(nz.coh_z.median()) if len(nz) else None,
                "zq_median": float(nz.coh_zq.median()) if len(nz) else None,
                "znb_median": float(nz.coh_znb.median()) if len(nz) else None}
        y = (d.cls == 1).to_numpy()
        r["training_free"] = {k: roc_auc_score(y, CoherenceTest(k, loss).score(d))
                              for k in ("coh_z", "coh_zq", "coh_znb")}
        base = feature_sets(c)["all"]
        variants = {"published (Poisson z)": base,
                    "quasi-Poisson z": [f if f != "coh_z" else "coh_zq" for f in base],
                    "negative-binomial z": [f if f != "coh_z" else "coh_znb" for f in base],
                    "published + phi, ac1": base + ["coh_phi", "coh_ac1"]}
        r["ecta"] = {}
        for k, fs in variants.items():
            r["ecta"][k] = stage_metrics(d.cls.to_numpy(), d.stage.to_numpy(), _oof(d, c, fs))
            print(c, k, _r(r["ecta"][k]), flush=True)
        print(c, "training-free", _r(r["training_free"]), flush=True)
        res[c] = r
    _save("dispersion", res)


# ---------------------------------------------------------------------------
# R1.8: window length for sampling loggers and polling testers
# ---------------------------------------------------------------------------
def window2():
    p = ph.ContactParams()
    res = {}
    S = [s for s in loaders.all_frame_sessions() if s.vehicle not in loaders.FULLBUS_VEHICLES]
    P = loaders.all_poll_sessions()
    for c, Ws, nominal in (("sampler", (30.0, 60.0, 120.0), 60.0), ("poll", (60.0, 120.0, 240.0), 120.0)):
        res[c] = {}
        for W in Ws:
            if W == nominal:
                d = _load(c)
                d = d[d.seed == 0].reset_index(drop=True)
            elif c == "sampler":
                r = Parallel(n_jobs=4)(delayed(_passive_session)(s, W, 0, p, None, 0.2) for s in S)
                d = pd.DataFrame([x for rr, _ in r for x in rr]).fillna(0.0)
            else:
                r = Parallel(n_jobs=4)(delayed(_poll_session)(s, W, W / 2, 0, p, 1.0) for s in P)
                d = pd.DataFrame([x for rr, _ in r for x in rr]).fillna(0.0)
            s = _oof(d, c)
            res[c][f"{W:g}s"] = dict(stage_metrics(d.cls.to_numpy(), d.stage.to_numpy(), s), n_windows=int(len(d)))
            print("window2", c, W, _r(res[c][f"{W:g}s"]), flush=True)
    _save("window2", res)


# ---------------------------------------------------------------------------
# R3.10: number of injection seeds
# ---------------------------------------------------------------------------
def seeds():
    f = paths.CACHE / "ds_fullbus_s3to9.parquet"
    if not f.exists():
        build("fullbus", seeds=tuple(range(3, 10)), tag="_s3to9")
    d = pd.concat([_load("fullbus"), _load("fullbus", "_s3to9")], ignore_index=True)
    res = {"per_seed": {}, "pooled": {}}
    for sd in range(10):
        g = d[d.seed == sd].reset_index(drop=True)
        res["per_seed"][sd] = stage_metrics(g.cls.to_numpy(), g.stage.to_numpy(), _oof(g, "fullbus"))
        print("seed", sd, _r(res["per_seed"][sd]), flush=True)
    for k in (1, 2, 3, 5, 10):
        g = d[d.seed < k].reset_index(drop=True)
        res["pooled"][k] = stage_metrics(g.cls.to_numpy(), g.stage.to_numpy(), _oof(g, "fullbus"))
        print("pooled k", k, _r(res["pooled"][k]), flush=True)
    a = np.array([v["auroc_all"] for v in res["per_seed"].values()])
    res["per_seed_auroc_mean_sd"] = [float(a.mean()), float(a.std(ddof=1))]
    for k in (1, 2, 3, 5, 10):   # running mean of the per-seed estimates and its standard error
        res.setdefault("running", {})[k] = [float(a[:k].mean()), float(a[:k].std(ddof=1) / np.sqrt(k)) if k > 1 else None]
    _save("seeds", res)


# ---------------------------------------------------------------------------
# R2, R3.8: manufacturer generalisation on the full-bus corpus
# ---------------------------------------------------------------------------
MAKE = {"KIA-Soul": "KIA", "MIRGU-car": "MIRGU (undisclosed make)", "GM-Impala": "GM", "GM-Traverse": "GM",
        "GM-Silverado": "GM", "Subaru-Forester": "Subaru"}


def manufacturer():
    d = _load("fullbus")
    mk = d.vehicle.map(MAKE).to_numpy()
    res = {}
    # leave-one-manufacturer-out: train on the other makes only
    F = [(np.flatnonzero(mk != m), np.flatnonzero(mk == m)) for m in np.unique(mk)]
    s = _oof(d, "fullbus", folds_=F)
    for m in np.unique(mk):
        ii = mk == m
        res[f"test {m} (trained on other makes)"] = stage_metrics(d.cls.to_numpy()[ii], d.stage.to_numpy()[ii], s[ii])
    res["pooled leave-one-make-out"] = stage_metrics(d.cls.to_numpy(), d.stage.to_numpy(), s)
    # GM-only training vs non-GM-only training, tested on the other group
    gm = mk == "GM"
    F2 = [(np.flatnonzero(gm), np.flatnonzero(~gm)), (np.flatnonzero(~gm), np.flatnonzero(gm))]
    s2 = _oof(d, "fullbus", folds_=F2)
    res["train GM only -> test non-GM"] = stage_metrics(d.cls.to_numpy()[~gm], d.stage.to_numpy()[~gm], s2[~gm])
    res["train non-GM only -> test GM"] = stage_metrics(d.cls.to_numpy()[gm], d.stage.to_numpy()[gm], s2[gm])
    # reference: leave-one-vehicle-out scores of the main experiment, split by group
    o = pd.read_parquet(paths.CACHE / "oof_fullbus.parquet")
    og = o.vehicle.map(MAKE).to_numpy() == "GM"
    res["LOVO (main), GM vehicles"] = stage_metrics(o.cls.to_numpy()[og], o.stage.to_numpy()[og], o[PROP].to_numpy()[og])
    res["LOVO (main), non-GM vehicles"] = stage_metrics(o.cls.to_numpy()[~og], o.stage.to_numpy()[~og], o[PROP].to_numpy()[~og])
    for k, v in res.items():
        print(f"{k:42s}", _r(v), flush=True)
    _save("manufacturer", res)


# ---------------------------------------------------------------------------
# R1.9: uncertainty with three vehicles; R1.10: accumulation for low-rate tools
# ---------------------------------------------------------------------------
def smallfleet():
    res = {}
    for c in ("sampler", "poll"):
        o = pd.read_parquet(paths.CACHE / f"oof_{c}.parquet")
        res[c] = {"per_vehicle": {}}
        for v, g in o.groupby("vehicle"):
            res[c]["per_vehicle"][v] = dict(stage_metrics(g.cls.to_numpy(), g.stage.to_numpy(), g[PROP].to_numpy()),
                                            n_healthy=int((g.cls == 0).sum()))
        y = (o.cls == 1).to_numpy()
        s = o[PROP].to_numpy()
        # window-level bootstrap within vehicles (ignores between-vehicle variance) vs vehicle bootstrap
        rng = np.random.default_rng(0)
        bw = []
        for _ in range(500):
            ii = np.concatenate([rng.choice(np.flatnonzero(o.vehicle == v), (o.vehicle == v).sum())
                                 for v in o.vehicle.unique()])
            bw.append(roc_auc_score(y[ii], s[ii]))
        res[c]["auroc"] = float(roc_auc_score(y, s))
        res[c]["ci_window_bootstrap"] = [float(np.percentile(bw, 2.5)), float(np.percentile(bw, 97.5))]
        res[c]["ci_vehicle_bootstrap"] = group_bootstrap(o.vehicle.to_numpy(), lambda ii: roc_auc_score(y[ii], s[ii]))
        a = [v["auroc_all"] for v in res[c]["per_vehicle"].values()]
        res[c]["per_vehicle_range"] = [float(min(a)), float(max(a))]
        print(c, _r({k: v for k, v in res[c].items() if k != "per_vehicle"}), flush=True)
        for v, r in res[c]["per_vehicle"].items():
            print("   ", v, _r(r), flush=True)
    _save("smallfleet", res)


def accum_small(n_draw=50, seed=0):
    """Pool the log-odds of K windows of the same vehicle and condition
    (the persistent-fault argument of the VED accumulation, Fig. 7)."""
    res = {}
    rng = np.random.default_rng(seed)
    for c in ("sampler", "poll", "fullbus"):
        o = pd.read_parquet(paths.CACHE / f"oof_{c}.parquet")
        o = o[o.seed == 0]
        p = o[PROP].clip(1e-6, 1 - 1e-6)
        o = o.assign(lo=np.log(p / (1 - p)), cond=o.cls.astype(str) + "_" + o.stage.astype(str))
        res[c] = {}
        for K in (1, 3, 5, 10, 20):
            rows = []
            for (veh, cond), g in o.groupby(["vehicle", "cond"]):
                x = g.lo.to_numpy()
                if len(x) < K:
                    continue
                for _ in range(n_draw):
                    rows.append((cond, x[rng.choice(len(x), K, replace=False)].mean()))
            dd = pd.DataFrame(rows, columns=["cond", "s"])
            r = {}
            for st in (1, 2, 3):
                mh = (dd.cond == "0_0") | (dd.cond == f"1_{st}")
                r[f"s{st}_vs_healthy"] = roc_auc_score(dd.cond[mh] == f"1_{st}", dd.s[mh])
                mc = (~dd.cond.str.startswith("1_")) | (dd.cond == f"1_{st}")
                r[f"s{st}_vs_all_negatives"] = roc_auc_score(dd.cond[mc] == f"1_{st}", dd.s[mc])
            res[c][K] = r
            print("accum", c, K, _r(r), flush=True)
    _save("accum_small", res)


# ---------------------------------------------------------------------------
# R1.13: transient (non-persistent) anomalies
# ---------------------------------------------------------------------------
def transient(K=10, n_draw=200, seed=0):
    """A healthy vehicle whose K-trip history contains a fraction q of
    anomalous trips (a transient event: a reseated tool, a one-off loose
    connection, interference), versus a persistently worn connector.

    Transient trips are drawn from the same vehicle's out-of-fold scores of
    (a) confounder trips (ECU-side, EMI, random loss) and (b) DLC-wear trips
    (worst case: a transient that looks exactly like wear).  Pooling rules:
    mean log-odds (published), median log-odds, and k-of-K voting."""
    o = pd.read_parquet(paths.CACHE / "oof_ved.parquet")
    o = o[o.seed == 0]
    p = o[PROP].clip(1e-6, 1 - 1e-6)
    o = o.assign(lo=np.log(p / (1 - p)))
    rng = np.random.default_rng(seed)
    by = {v: g for v, g in o.groupby("vehicle")}
    thr1 = float(np.quantile(o.loc[o.cls == 0, "lo"], 0.99))          # per-trip threshold for voting
    rules = {"mean": lambda x: x.mean(), "median": lambda x: np.median(x),
             "vote (share of alarmed trips)": lambda x: np.mean(x > thr1)}
    def draw(g, q, src):
        h = g.lo[g.cls == 0].to_numpy()
        a = g.lo[src(g)].to_numpy()
        if len(h) < K or len(a) == 0:
            return None
        k = int(round(q * K))
        return np.r_[rng.choice(h, K - k, replace=False), rng.choice(a, k, replace=True)]
    sources = {"confounder": lambda g: g.cls >= 2,
               "moderate-wear-like": lambda g: (g.cls == 1) & (g.stage == 2),
               "severe-wear-like": lambda g: (g.cls == 1) & (g.stage == 3)}
    res = {"K": K}
    pers = {st: [] for st in (2, 3)}
    for g in by.values():
        for st in (2, 3):
            a = g.lo[(g.cls == 1) & (g.stage == st)].to_numpy()
            if len(a) >= K:
                pers[st] += [rng.choice(a, K, replace=False) for _ in range(n_draw // 10)]
    healthy0 = [x for g in by.values() for _ in range(n_draw // 10) if (x := draw(g, 0.0, sources["confounder"])) is not None]
    for rule, fn in rules.items():
        h0 = np.array([fn(x) for x in healthy0])
        thr = float(np.quantile(h0, 0.99))           # 1% vehicle-level false alarms with no transients
        r = {"threshold": thr,
             "tpr_persistent_moderate": float(np.mean([fn(x) > thr for x in pers[2]])),
             "tpr_persistent_severe": float(np.mean([fn(x) > thr for x in pers[3]]))}
        for sname, src in sources.items():
            for q in (0.1, 0.2, 0.3, 0.5):
                xs = [x for g in by.values() for _ in range(n_draw // 10) if (x := draw(g, q, src)) is not None]
                r[f"fpr_{sname}_q{q:g}"] = float(np.mean([fn(x) > thr for x in xs]))
        res[rule] = r
        print("transient", rule, _r(r), flush=True)
    _save("transient", res)


# ---------------------------------------------------------------------------
# R1.15: the prognosis subset of VED
# ---------------------------------------------------------------------------
def ved_subset():
    from .prognosis import eligible
    p = ph.ContactParams()
    T = ved.trips(min_dur=150.0)
    by = {}
    for L in T:
        by.setdefault(L.vehicle, []).append(L)
    E = eligible(T)
    rows = []
    for v, Ls in by.items():
        days = np.array([L.day for L in Ls])
        dur = np.array([L.t[-1] - L.t[0] for L in Ls])
        exp_ = np.array([ved.trip_exposure(L, p) for L in Ls])
        spd = np.concatenate([L.speed[1] for L in Ls])
        rpm = np.concatenate([L.rpm[1] for L in Ls])
        span = float(days.max() - days.min())
        rows.append(dict(vehicle=v, eligible=v in E, n_trips=len(Ls), span_days=span,
                         trip_min_median=float(np.median(dur) / 60), speed_mean=float(np.nanmean(spd)),
                         rpm_mean=float(np.nanmean(rpm)), exposure_total=float(exp_.sum()),
                         exposure_per_day=float(exp_.sum() / max(span, 1.0))))
    df = pd.DataFrame(rows)
    df["veh"] = df.vehicle.str.replace("VED-", "").astype(int)
    try:
        st = loaders.ved_static()[["veh", "type"]]
        df = df.merge(st, on="veh", how="left")
    except Exception as e:                       # static tables are optional
        print("no static data:", e)
        df["type"] = "unknown"
    cols = ["n_trips", "span_days", "trip_min_median", "speed_mean", "rpm_mean", "exposure_per_day"]
    res = {"n_vehicles_with_trips": int(len(df)), "n_eligible": int(df.eligible.sum()),
           "criteria": "at least 60 trips of at least 150 s spanning at least 200 days"}
    for k, g in (("eligible", df[df.eligible]), ("not eligible", df[~df.eligible]), ("all", df)):
        res[k] = {c: [float(g[c].quantile(0.25)), float(g[c].median()), float(g[c].quantile(0.75))] for c in cols}
        res[k]["vehicle_types"] = g["type"].fillna("unknown").value_counts().to_dict()
        res[k]["n"] = int(len(g))
    # does the subset differ in per-trip detection? (main VED out-of-fold scores)
    o = pd.read_parquet(paths.CACHE / "oof_ved.parquet")
    el = o.vehicle.isin(set(E)).to_numpy()
    for k, m in (("detection_eligible", el), ("detection_not_eligible", ~el)):
        res[k] = stage_metrics(o.cls.to_numpy()[m], o.stage.to_numpy()[m], o[PROP].to_numpy()[m])
    df.to_csv(paths.RESULTS / "revision_ved_vehicles.csv", index=False)
    print(json.dumps(res, indent=1, default=float))
    _save("ved_subset", res)


# ---------------------------------------------------------------------------
# R1.12: observability law, predicted vs measured event counts
# ---------------------------------------------------------------------------
def overlap():
    from .observability import CORPORA, expected_rates
    res = {}
    for c, (unit, W, stat) in CORPORA.items():
        d = _load(c)
        d = d[d.seed == 0]
        h = d[d.cls == 0]
        Wc = W if W else None
        base = (h[stat] * (h["W"] if Wc is None else Wc) / 60).groupby(h.vehicle).mean()
        rate_col = "rate" if unit in ("frame", "sample") else "txn_rate"
        w = d[d.cls == 1].copy()
        Ww = w["W"] if Wc is None else pd.Series(Wc, index=w.index)
        meas = w[stat] * Ww / 60 - w.vehicle.map(base)
        ru = h.groupby("vehicle")[rate_col].median().to_dict()
        pred = []
        for veh_, R_, ex_, Wi in zip(w.vehicle, w.R, w.exc_mean, Ww):
            a_sig, a_pwr, _ = expected_rates(float(R_), float(ex_) if ex_ > 0 else 0.6, ru[veh_], unit)
            pred.append((a_sig + a_pwr) * Wi)
        w["pred"], w["meas"] = np.asarray(pred), meas.to_numpy()
        r = {}
        for st in (1, 2, 3):
            g = w[w.stage == st]
            r[f"s{st}"] = {"pred_mean": float(g.pred.mean()), "meas_mean": float(g.meas.mean()),
                           "ratio_meas_pred": float(g.meas.mean() / max(g.pred.mean(), 1e-9))}
        bins = pd.qcut(w.pred.rank(method="first"), 8, labels=False)
        r["by_pred_octile"] = [{"pred": float(g.pred.mean()), "meas": float(g.meas.mean())} for _, g in w.groupby(bins)]
        r["spearman_window_level"] = float(spearmanr(w.pred, w.meas).correlation)
        res[c] = r
        print("overlap", c, {k: v for k, v in r.items() if k.startswith("s")}, r["spearman_window_level"], flush=True)
    _save("overlap", res)


# ---------------------------------------------------------------------------
# R2: tool symptoms versus resistance (justification of the 20-ohm level)
# ---------------------------------------------------------------------------
def rcurve():
    from .observability import expected_rates
    p = ph.ContactParams()
    out = []
    for R in (1, 2, 4, 6, 8, 10, 12, 15, 20, 25, 30, 40, 60):
        v = 0.6
        a_sig_f, a_pwr_f, rr = expected_rates(R, v, 1500.0, "frame")
        a_sig_t, a_pwr_t, rt = expected_rates(R, v, 10.0, "txn")
        Tr_poll = (p.poll_reset_lo + p.poll_reset_hi) / 2
        out.append(dict(R=R, interruptions_per_s=float(ph.interruption_rate(R, np.array([v]), p)[0]),
                        brownouts_per_hour=rr * 3600,
                        frame_loss_pct=100 * min((a_sig_f + a_pwr_f) / 1500.0, 1.0),
                        txn_loss_pct=100 * min(a_sig_t / 10.0 + rt * Tr_poll, 1.0),
                        tester_offline_pct=100 * min(rt * Tr_poll, 1.0)))
        print(_r(out[-1]), flush=True)
    _save("rcurve", {"v": 0.6, "frame_rate": 1500.0, "txn_rate": 10.0, "rows": out})


# ---------------------------------------------------------------------------
# R1.11: stronger deep baselines
# ---------------------------------------------------------------------------
class _CNNLarge(SeqCNN):
    """Wider CNN (64-128-128 channels, dropout) trained longer with early stopping."""

    def __init__(self, n_in, n_out=5, seed=0, epochs=40):
        super().__init__(n_in, n_out, seed, epochs)
        import torch
        nn = torch.nn
        torch.manual_seed(seed)
        self.net = nn.Sequential(
            nn.Conv1d(n_in, 64, 7, padding=3), nn.BatchNorm1d(64), nn.ReLU(), nn.MaxPool1d(2),
            nn.Conv1d(64, 128, 5, padding=2), nn.BatchNorm1d(128), nn.ReLU(), nn.MaxPool1d(2),
            nn.Conv1d(128, 128, 3, padding=1), nn.BatchNorm1d(128), nn.ReLU(), nn.MaxPool1d(2),
            nn.Conv1d(128, 128, 3, padding=1), nn.ReLU(), nn.AdaptiveMaxPool1d(1), nn.Flatten(),
            nn.Dropout(0.3), nn.Linear(128, n_out))


def _fit_es(model, X, y, Xv, yv, epochs, patience=5):
    """Mini-batch training with early stopping on a vehicle-disjoint validation split."""
    import copy
    import torch
    model.mu = X.mean(axis=(0, 2), keepdims=True)
    model.sd = X.std(axis=(0, 2), keepdims=True) + 1e-6
    Xt = torch.tensor((X - model.mu) / model.sd, dtype=torch.float32)
    yt = torch.tensor(y, dtype=torch.long)
    w = np.bincount(y, minlength=model.n_out).astype(float)
    lossf = torch.nn.CrossEntropyLoss(weight=torch.tensor(w.sum() / (w + 1) / model.n_out, dtype=torch.float32))
    opt = torch.optim.AdamW(model.net.parameters(), 1e-3, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, epochs)
    g = torch.Generator().manual_seed(0)
    best, best_state, bad, hist = -1.0, None, 0, []
    for ep in range(epochs):
        model.net.train()
        perm = torch.randperm(len(Xt), generator=g)
        for i in range(0, len(Xt), 128):
            b = perm[i:i + 128]
            opt.zero_grad()
            lossf(model.net(Xt[b]), yt[b]).backward()
            opt.step()
        sched.step()
        model.net.eval()
        pv = model.proba(Xv)[:, 1]
        auc = roc_auc_score(yv == 1, pv)
        hist.append(float(auc))
        if auc > best + 1e-4:
            best, best_state, bad = auc, copy.deepcopy(model.net.state_dict()), 0
        else:
            bad += 1
            if bad >= patience:
                break
    model.net.load_state_dict(best_state)
    model.net.eval()
    return model, hist


def deep2(max_train=40000, epochs=40):
    d = _load("fullbus")
    seq = np.load(paths.CACHE / "seq_fullbus.npy", mmap_mode="r")
    yc = d.cls.to_numpy().astype(int)
    veh = d.vehicle.to_numpy()
    rng = np.random.default_rng(0)
    res = {}
    for name, mk in (("CNN-large (early stopping)", lambda n: _CNNLarge(n, 5, epochs=epochs)),
                     ("Transformer-large (4 layers, d=64)", lambda n: _TransformerLarge(n))):
        t0 = time.time()
        s = np.zeros(len(d))
        hists = {}
        for tr, te in folds(d, "fullbus"):
            vt = rng.choice(np.unique(veh[tr]))                 # one training vehicle for validation
            val = tr[veh[tr] == vt]
            fit = tr[veh[tr] != vt]
            fit = np.sort(fit if len(fit) <= max_train else rng.choice(fit, max_train, replace=False))
            val = np.sort(val if len(val) <= 8000 else rng.choice(val, 8000, replace=False))
            m, h = _fit_es(mk(seq.shape[1]), np.asarray(seq[fit]), yc[fit], np.asarray(seq[val]), yc[val], epochs)
            s[te] = m.proba(np.asarray(seq[te]))[:, 1]
            hists[str(veh[te][0])] = h
            print(f"  deep2 {name} fold {veh[te][0]} epochs {len(h)} best val {max(h):.3f} ({time.time() - t0:.0f}s)", flush=True)
        r = stage_metrics(yc, d.stage.to_numpy(), s)
        r["auroc_all_ci"] = group_bootstrap(veh, lambda ii: roc_auc_score(yc[ii] == 1, s[ii]))
        r["val_history"] = hists
        r["seconds"] = time.time() - t0
        res[name] = r
        print("deep2", name, _r({k: v for k, v in r.items() if not isinstance(v, dict)}), flush=True)
        o = pd.read_parquet(paths.CACHE / "oof_fullbus.parquet")
        o[name] = s
        o.to_parquet(paths.CACHE / "oof_fullbus.parquet")
    _save("deep2", res)


class _TransformerLarge(SeqTransformer):
    def __init__(self, n_in, n_out=5, seed=0):
        import torch
        nn = torch.nn
        torch.manual_seed(seed)
        self.max_tokens, self.n_out, self.epochs = 150, n_out, 40
        max_tokens, d = 150, 64

        class Net(nn.Module):
            def __init__(s):
                super().__init__()
                s.emb = nn.Linear(n_in, d)
                s.pos = nn.Parameter(torch.zeros(1, max_tokens, d))
                layer = nn.TransformerEncoderLayer(d, 4, 4 * d, dropout=0.1, batch_first=True)
                s.enc = nn.TransformerEncoder(layer, 4)
                s.out = nn.Linear(d, n_out)

            def forward(s, x):
                T = x.shape[-1]
                if T > max_tokens:
                    k = int(np.ceil(T / max_tokens))
                    x = torch.nn.functional.avg_pool1d(x, k, k, ceil_mode=True)
                h = s.emb(x.transpose(1, 2))
                h = h + s.pos[:, : h.shape[1]]
                return s.out(s.enc(h).mean(1))

        self.net = Net()



# ---------------------------------------------------------------------------
# Out-of-fold scores of ECTA only (the published evaluate.py also retrains the
# deep baselines; the revision analyses need only ECTA's scores)
# ---------------------------------------------------------------------------
def oof_lite(*corpora):
    from .evaluate import CLASS_NAMES  # noqa: F401
    for c in (corpora or ("fullbus", "sampler", "poll", "ved")):
        t0 = time.time()
        d = _load(c)
        y = (d.cls == 1).astype(int).to_numpy()
        yc = d.cls.to_numpy().astype(int)
        feats = feature_sets(c)["all"]
        s = np.zeros(len(d))
        P = np.zeros((len(d), 5))
        for tr, te in folds(d, c):
            s[te] = GBM(feats).fit(d.iloc[tr], y[tr]).score(d.iloc[te])
            P[te] = GBM(feats, multiclass=True).fit(d.iloc[tr], yc[tr]).score(d.iloc[te])
        o = pd.DataFrame({PROP: s})
        o[["cls", "stage", "vehicle", "session", "R", "seed"]] = d[["cls", "stage", "vehicle", "session", "R", "seed"]]
        for k in range(5):
            o[f"p_cls{k}"] = P[:, k]
        o.to_parquet(paths.CACHE / f"oof_{c}.parquet")
        print(f"oof_lite {c}: AUROC {roc_auc_score(y, s):.4f} ({time.time() - t0:.0f}s)", flush=True)


def overlap_poll():
    """Polling tools: gap counts are not additive (one brown-out replaces many
    ordinary gaps with a single long one), so compare the predicted share of
    lost time with the measured excess-time fraction instead."""
    from .observability import expected_rates
    p = ph.ContactParams()
    Tr = (p.poll_reset_lo + p.poll_reset_hi) / 2
    res = {}
    for c in ("poll", "ved"):
        d = _load(c)
        d = d[d.seed == 0]
        h = d[d.cls == 0]
        base = h.groupby("vehicle").excess_frac.mean()
        ru = h.groupby("vehicle").txn_rate.median()
        w = d[d.cls == 1].copy()
        pred = []
        for veh_, R_, ex_ in zip(w.vehicle, w.R, w.exc_mean):
            a_sig, _, rr = expected_rates(float(R_), float(ex_) if ex_ > 0 else 0.6, ru[veh_], "txn")
            pred.append(min(rr * Tr + a_sig * p.poll_timeout, 1.0))
        w["pred"], w["meas"] = pred, (w.excess_frac - w.vehicle.map(base)).to_numpy()
        r = {f"s{st}": {"pred_lost_time": float(g.pred.mean()), "meas_lost_time": float(g.meas.mean())}
             for st, g in w.groupby("stage")}
        oc = pd.qcut(w.pred.rank(method="first"), 8, labels=False)
        r["by_pred_octile"] = [{"pred": float(g.pred.mean()), "meas": float(g.meas.mean())} for _, g in w.groupby(oc)]
        r["spearman_window_level"] = float(spearmanr(w.pred, w.meas).correlation)
        res[c] = r
        print("overlap_poll", c, r["spearman_window_level"], {k: v for k, v in r.items() if k.startswith("s")}, flush=True)
    _save("overlap_poll", res)


if __name__ == "__main__":
    a = sys.argv[1:]
    task, args = a[0], a[1:]
    globals()[task](*args)
