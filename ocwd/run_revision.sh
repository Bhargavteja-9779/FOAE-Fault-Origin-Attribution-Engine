#!/usr/bin/env bash
# Additional analyses of the first revision (run after ocwd/run_all.sh has built the caches).
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH=.
R="python -m ocwd.experiments.revision"
$R oof_lite                      # out-of-fold ECTA scores (same as evaluate.py, without deep models)
$R rcurve
$R robust2 fullbus
$R robust2 ved
for c in fullbus ved; do
  OCWD_PROXY_WE=1.0 $R robust_calib $c
  OCWD_PROXY_WE=0.0 $R robust_calib $c
done
$R window2
$R seeds
$R manufacturer
$R smallfleet
$R accum_small
$R transient
$R overlap
$R overlap_poll
$R ved_subset
# sensitivity of the feature definitions (one process per configuration)
$R subbuild nom
OCWD_ORACLE_EXC=1 $R subbuild oracle
OCWD_PERIODIC_FRAC=0.4 $R subbuild frac04 fullbus sampler
OCWD_PERIODIC_FRAC=0.8 $R subbuild frac08 fullbus sampler
OCWD_PERIODIC_LO=0.7 OCWD_PERIODIC_HI=1.3 $R subbuild band13 fullbus sampler
$R compare oracle frac04 frac08 band13
OCWD_DISPERSION=1 $R dispersion
# prognosis: failure-level sensitivity (needs the prognosis cache of run_all.sh)
python - <<'PY'
from ocwd.experiments.prognosis import evaluate
for r in (10.0, 15.0):
    evaluate(r_fail=r)
PY
$R deep2
python -m ocwd.experiments.figures_revision
python -m ocwd.experiments.graphical_abstract
python -m ocwd.experiments.supplement_revision ocwd/results/supp_revision.tex
echo "Done: revision results in ocwd/results (revision_*.json), figures in ocwd/figures"
