"""Figures added in the first revision.

    python -m ocwd.experiments.figures_revision
"""
from __future__ import annotations

import json

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from .. import paths
from .figures import BLUE, ORANGE, RED, AQUA, VIOLET, INK2, MUTED, FIG  # noqa: F401  (also sets rcParams)


def _j(name):
    with open(paths.RESULTS / name, encoding="utf-8") as fh:
        return json.load(fh)


def fig_rcurve():
    """(a) Model-derived tool symptoms vs contact resistance; (b) trend-alarm
    performance vs the failure level used to define 'failure'."""
    r = _j("revision_rcurve.json")["rows"]
    R = np.array([x["R"] for x in r], float)
    fig, ax = plt.subplots(1, 2, figsize=(7.0, 2.5))
    a = ax[0]
    a.axvspan(1.5, 6, color=ORANGE, alpha=0.08, lw=0)
    a.axvspan(6, 30, color=RED, alpha=0.08, lw=0)
    a.plot(R, [x["frame_loss_pct"] for x in r], color=BLUE, marker="o", ms=3, label="full-bus: frames lost")
    a.plot(R, [x["tester_offline_pct"] for x in r], color=RED, marker="s", ms=3, label="polling: tester offline")
    a.set_xscale("log")
    a.set_xlabel(r"contact resistance $R$ ($\Omega$)")
    a.set_ylabel("share of time / frames (%)")
    a.set_ylim(0, 100)
    for x in (6, 10, 15, 20):
        a.axvline(x, color=MUTED, lw=0.5, ls=":")
    a.text(2.9, 90, "moderate", ha="center", fontsize=6.5, color=INK2)
    a.text(13, 90, "severe", ha="center", fontsize=6.5, color=INK2)
    a.legend(frameon=False, loc="center left", fontsize=6.5)
    a.set_title("(a) model-derived symptoms at mean excitation", loc="left")
    b = ax[1]
    lv, timely, fa, prior_t, prior_fa = [], [], [], [], []
    for x in (6, 10, 15, 20):
        f = paths.RESULTS / f"prognosis_R{x}.json"
        if not f.exists():
            continue
        m = _j(f.name)["methods"]
        tr, fl = "linear", "fleet"        # HI trend alarm; fleet-reliability schedule
        lv.append(x)
        timely.append(100 * m[tr]["timely_rate"])
        fa.append(100 * m[tr]["false_alarm_rate_nonfailing"])
        prior_t.append(100 * m[fl]["timely_rate"])
        prior_fa.append(100 * m[fl]["false_alarm_rate_nonfailing"])
    b.plot(lv, timely, color=BLUE, marker="o", ms=3, label="HI trend alarm: timely")
    b.plot(lv, fa, color=BLUE, marker="o", ms=3, ls="--", label="HI trend alarm: false alarms")
    b.plot(lv, prior_t, color=MUTED, marker="s", ms=3, label="fleet reliability: timely")
    b.plot(lv, prior_fa, color=MUTED, marker="s", ms=3, ls="--", label="fleet reliability: false alarms")
    b.set_xlabel(r"failure level $R_{\mathrm{fail}}$ ($\Omega$)")
    b.set_ylabel("% of vehicles")
    b.set_xticks(lv)
    b.set_ylim(0, 100)
    b.legend(frameon=False, fontsize=6, loc="upper center", bbox_to_anchor=(0.5, -0.22), ncol=2)
    b.set_title("(b) early warning vs failure definition (VED)", loc="left")
    fig.subplots_adjust(wspace=0.28)
    fig.savefig(FIG / "fig_rcurve.pdf")
    plt.close(fig)


def fig_sensitivity():
    """Full-bus and VED AUROC (wear vs all) under every test-time perturbation."""
    rows = []
    for corpus, files in (("fullbus", ("robustness_fullbus.json", "revision_robust2_fullbus.json")),
                          ("ved", ("robustness_ved.json", "revision_robust2_ved.json"))):
        for f in files:
            if not (paths.RESULTS / f).exists():
                continue
            res = _j(f)["results"]
            for k, v in res.items():
                if k == "nominal" and "robust2" in f:
                    continue
                rows.append((corpus, k, v.get("auroc", v.get("auroc_all")),
                             v.get("auroc_s3", v.get("s3_vs_healthy"))))
    LAB = {"nominal": "nominal (matched physics)", "sigma=0.5": r"fluctuation spread $\sigma$ = 0.5",
           "sigma=1.2": r"fluctuation spread $\sigma$ = 1.2", "d0 x0.25": r"median duration $d_0\times$1/4",
           "d0 x4": r"median duration $d_0\times$4", "nu0 x0.5": r"opportunity rate $\nu_0\times$0.5",
           "nu0 x2": r"opportunity rate $\nu_0\times$2", "R_th=3": r"threshold $R_{th}$ = 3 $\Omega$",
           "R_th=15": r"threshold $R_{th}$ = 15 $\Omega$", "p_power=0.1": "supply-pin share 0.1",
           "p_power=0.6": "supply-pin share 0.6", "holdup=0.5ms": "tool hold-up 0.5 ms",
           "holdup=10ms": "tool hold-up 10 ms", "road noise 0": "no unobserved road input",
           "road noise x2": "unobserved road input x2", "engine-only excitation": "engine-only excitation",
           "road-only excitation": "road-only excitation"}
    names = []
    for _, k, _, _ in rows:
        if k not in names:
            names.append(k)
    fig, ax = plt.subplots(figsize=(3.5, 0.16 * len(names) + 0.8))
    y = {n: i for i, n in enumerate(names[::-1])}
    for corpus, col, mk in (("fullbus", BLUE, "o"), ("ved", ORANGE, "s")):
        pts = [(a, y[k]) for c, k, a, _ in rows if c == corpus]
        ax.scatter([p[0] for p in pts], [p[1] for p in pts], color=col, marker=mk, s=10, zorder=3,
                   label="full-bus (3 held-out vehicles)" if corpus == "fullbus" else "VED (held-out half)")
        nom = [a for c, k, a, _ in rows if c == corpus and k == "nominal"]
        if nom:
            ax.axvline(nom[0], color=col, lw=0.6, ls=":")
    ax.set_yticks(list(y.values()))
    ax.set_yticklabels([LAB.get(k, k) for k in y.keys()], fontsize=6)
    first_new = "durations exponential"
    if first_new in y:
        ax.axhline(y[first_new] + 0.5, color=MUTED, lw=0.6)
        ax.text(0.958, y[first_new] + 0.25, "added in revision", fontsize=5.5, color=INK2, va="top", ha="right")
    ax.set_xlabel("AUROC, wear vs. all (test physics mis-specified)")
    ax.legend(frameon=False, fontsize=6, loc="upper center", bbox_to_anchor=(0.35, -0.085), ncol=2)
    fig.savefig(FIG / "fig_robustness.pdf")
    plt.close(fig)


if __name__ == "__main__":
    fig_rcurve()
    fig_sensitivity()
    print("revision figures written to", FIG)
