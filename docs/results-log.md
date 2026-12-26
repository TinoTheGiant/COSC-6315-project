# Results log

Every real run against a real cluster, in order, with what it changed. A lab
notebook rather than a summary: entries are not edited once written, and a later
entry corrects an earlier one rather than rewriting it.

Simulator-only results are not recorded here. They live in `results/` and are
labelled as simulator throughout.

---

> **Correction, 14 November 2026.** Runs 1 to 3 below say "replication factor 3".
> That was the configuration's default, never a measurement: the pilot froze the
> rebalancer seconds after start-up without checking that up-replication had
> finished. Run 4, with the same start-up timing, read back two voters on every
> range of the harness table. The replica count in Runs 1 to 3 is therefore
> **unknown, most likely 2**, and every "replication factor 3" below should be
> read that way. From Run 5 the count is set and verified (ADR-0015).

## Run 1 — Cluster pilot #1, 8 October 2026

**Commit** `00eadd9`. GitHub Actions, `ubuntu-latest`, private repository, so a
**2-core / 7 GB** runner. Total duration 5m 22s. Six-node CockroachDB cluster,
replication factor 3, `netem` egress shaping.

First execution of any of the cluster code. Expected to fail; did not.

### What worked, first time

- **The Docker image built.** Moving the CockroachDB binary from its Red Hat base
  onto `debian:bookworm-slim` works, which was the single largest build risk.
- **The six-node cluster formed and initialized.**
- **The `netem` latency injection is accurate to 0.2 ms.** This is the headline
  engineering result and it retires the biggest technical risk in the project:

  | pair | configured | measured |
  |---|---|---|
  | us-east-1 -> us-west-2 | 65.0 | 65.1 |
  | us-east-1 -> eu-west-1 | 68.0 | 68.1 |
  | us-east-1 -> eu-central-1 | 88.0 | 88.2 |
  | us-east-1 -> ap-southeast-1 | 215.0 | 215.1 |
  | us-east-1 -> ap-northeast-1 | 145.0 | 145.1 |

  **This closes the `TODO(paper)` in `topology.py`.** On the cluster the RTT
  matrix is not an estimate of the world that needs a citation to defend; it is
  an experimental parameter, configured and then verified to a tenth of a
  millisecond. The paper still cites a public dataset for the *choice* of values.

### The gate: PASS

| placement | p50 | p95 | stdev |
|---|---|---|---|
| leaseholders co-located | 207.0 | 211.1 | 37.7 |
| leaseholders spread | 268.7 | 404.8 | 80.4 |

**p95 gap 193.7 ms, bootstrap 95% CI [190.8, 195.5].** The interval excludes zero
by two orders of magnitude.

**Placement measurably changes transaction latency on a real cluster.** The
reward signal the whole project depends on exists. The gate was scheduled for 12
October and cleared on the 8th.

### Two defects this run exposed

**1. Failure detection was broken.** `ALTER RANGE ... RELOCATE` reports `ok` or
the error text as a **column in its result set**, and `cockroach sql -e` exits 0
either way. The script checked only the return code, so it counted zero failures
whilst relocations were silently failing. Fixed: the result column is now parsed.

**2. `RELOCATE LEASE` can only target a store that already holds a replica.** The
run asked for leaseholders on all six regions and got two
(`['ap-southeast-1', 'us-east-1']`). With replication factor 3 across six nodes,
each range lives on three of them, so only three of the six stores are eligible
to take its lease. Round-robin lease placement therefore collapsed.

So **the gate's conclusion holds but the experiment was not the one described**:
it compared one region against two, not one against six. That the gap was still
194 ms makes the conclusion stronger rather than weaker, but the run must be
repeated honestly. Fixed: voters are moved before leases.

### One finding worth putting in the paper

**Co-locating the leaseholders still cost 207 ms at the median.** If all leases
sit in `us-east-1` and the client's gateway is `us-east-1`, a naive reading
expects single-digit latency. It is 207 ms because **writes need a quorum**, and
with replication factor 3 spread across continents, two of the three replicas are
far away. Every write pays a cross-region Raft round trip no matter where the
lease sits.

This is correct database behaviour and it is a useful result: **moving the lease
does not localize writes; the replicas have to move too.** It is a direct,
measured justification for the action space in
[ADR-0009](adr/ADR-0009-cockroachdb-for-sim-to-real-parity.md) carrying both
`MOVE_LEASE` and `MOVE_REPLICA` rather than leases alone, and it is the kind of
thing a reviewer asks about.

### Caveats on these numbers

- **2 cores.** Six CockroachDB nodes contending on two cores. The standard
  deviations, 37.7 and 80.4 ms, are high. The gap is roughly five times the
  larger of them, so the conclusion survives comfortably, but these are not
  publication-quality numbers. Re-run on a 4-core runner (public repository) for
  anything reported.
- **Transactions were issued serially**, so there is no queueing. Deliberate for
  a go/no-go, wrong for a headline measurement.
- **The client-to-gateway hop is unshaped.** The load generator runs on the host,
  not inside the network, so what is measured is cluster-internal cost. Worth one
  sentence in the methods section.
- `N` was 200 per case, chosen arbitrarily rather than by the standard-error
  procedure in [`harness-architecture.md`](harness-architecture.md) section 5.
  That procedure still needs running.

### What changes because of this run

1. The gate is cleared. Agent work is unblocked, four days early.
2. The `TODO(paper)` on the RTT matrix is answered by construction.
3. The action space must account for `MOVE_LEASE` being valid only to stores
   already holding a replica. See the amendment to
   [ADR-0009](adr/ADR-0009-cockroachdb-for-sim-to-real-parity.md).
4. Re-run the gate on the fixed script before any number from it is reported.

---

## Run 2 — Cluster pilot #2, 20 October 2026

**Commit** `a9d1045`. GitHub Actions, `ubuntu-latest`, private repository, so
again a **2-core / 7 GB** runner. Total duration 9m 18s. Six nodes, replication
factor 3, `netem` egress shaping, 6 ranges of 2,000 rows.

This is the re-run that run 1 required. Run 1 compared one region against two,
not one against six, because `RELOCATE LEASE` silently refused every move to a
store holding no voting replica and `cockroach sql -e` exited 0 regardless. Both
defects were fixed on 11 October. **This entry supersedes run 1's gate verdict.**

### The gate: PASS, and the real effect is seven times larger

| | p50 (ms) | p95 (ms) | stdev (ms) |
|---|---|---|---|
| leaseholders co-located in us-east-1 | 272.7 | 275.5 | 48.8 |
| leaseholders spread across all six regions | 1013.4 | 1648.0 | 302.0 |

**p95 gap 1372.5 ms**, 95% bootstrap CI [1218.6, 1373.8]. Run 1 reported 193.7 ms
on the same statistic. The difference is the defect, not variance.

Placement confirmation is now in the log rather than assumed: case A observed
`['us-east-1']`, case B observed all six region names. Store IDs were resolved
from `crdb_internal.kv_store_status` joined to `kv_node_status`, which matters
because node IDs are assigned in join order: this run's mapping was
`us-east-1: 1, us-west-2: 2, eu-central-1: 3, eu-west-1: 4, ap-northeast-1: 5,
ap-southeast-1: 6`, which is not the configuration order.

Latency injection remains accurate, now to 0.1 ms across the five measured pairs.

### Three things to be careful about when quoting this

**1. "Co-located" means the leases, not the data.** With replication factor 3
and one node per region, three voting replicas cannot fit in one region, so every
write pays a cross-region quorum acknowledgement even in case A. That is why the
co-located p50 is 272.7 ms rather than the single-digit figure an intra-region
RTT of 1 ms would suggest. The experiment therefore isolates the *leaseholder*
placement effect at fixed, spread replication. That is the right thing to
measure, because `MOVE_LEASE` is precisely the action it corresponds to, but the
paper must say so or the number reads as an error.

**2. The confidence interval is not a precision claim.** The point estimate of
1372.5 ms sits essentially on the interval's upper bound of 1373.8. A bootstrap
interval on a difference of p95s behaves this way when the p95 is close to the
largest observation, which is what happens at N = 200 transactions: the 95th
percentile is the 190th order statistic and a resample rarely exceeds it. The
verdict is safe regardless, because a 1,372 ms gap against a co-located standard
deviation of 48.8 ms is not a borderline call. But **N must be chosen by
measurement before any interval from this experiment goes in the paper**, which
is the open item the roadmap has carried since 7 October.

**3. Two cores, six nodes.** The workflow warns about this itself. Six
CockroachDB processes contending for two cores adds scheduling noise to the
quantity being measured, and it inflates both arms. A public repository would
get a 4-core / 16 GB runner at no cost. That is a decision about repository
visibility rather than a technical one, and it should be made before the final
measurements rather than after.

### Status

The gate is cleared properly. Placement measurably changes transaction latency on
a real six-region cluster, so the reward signal exists and the sim-to-real half of
the project is unblocked.

---

## Run 3 — Cluster pilot #3, 22 October 2026

**Commit** `f459c44`. GitHub Actions, `ubuntu-latest`, repository now **public**, so
a **4-core / 15 GB** runner. Total duration 27m 56s. Six nodes, replication
factor 3, **N = 1000 transactions per case**, up from 200.

Dispatched to settle the sample-size question the previous two runs left open.

### The gate still passes, and the interval halved

| | p50 (ms) | p95 (ms) | stdev (ms) |
|---|---|---|---|
| leaseholders co-located in us-east-1 | 441.5 | 446.6 | 78.4 |
| leaseholders spread across all six regions | 1015.3 | 1648.7 | 299.9 |

**p95 gap 1202.0 ms**, 95% bootstrap CI [1136.8, 1202.4].

Against run 2 at N = 200: the interval width fell from 155.2 ms to **65.6 ms**,
so quadrupling the sample more than halved it. That is the measurement the
limitations section of the midterm report promised and it can now be reported as
a methods result rather than as outstanding work. The point estimate still sits
at the interval's upper bound, so the degeneracy at the top is reduced rather
than removed: a difference of p95s remains a statistic whose upper tail resamples
poorly.

Latency injection accurate to 0.1 ms. Store mapping was again not the
configuration order (`us-west-2` came back as store 4 this time, store 2 last
time), which is the third run in a row confirming that node IDs follow join
order and must be resolved from the cluster.

### The finding is in the co-located arm, not the gap

The spread case is unchanged to within two milliseconds of run 2 on both
percentiles, 1015.3 against 1013.4 and 1648.7 against 1648.0. **The co-located
case got 62% slower**, 272.7 ms to 441.5 ms, despite twice the cores.

More cores and a slower result rules out CPU contention as the cause. What
changed is the offered load against one node: putting every lease in us-east-1
puts every write through one leaseholder, and at a thousand transactions that
node saturates in a way it did not at two hundred.

**This is the load-imbalance term in the reward, observed in a real system.**
Until now that term was justified by argument alone, namely that a policy could
cheat by piling all the work into one region. The cluster has now demonstrated
the cheat failing. It is a better result than the gap it was measured alongside
and it belongs in the paper ahead of it.

It also qualifies the simulator, whose analytic cost model has no queueing and
therefore cannot produce this effect. The simulator will understate the cost of
extreme concentration. Recorded in the threats to validity.


## Run 4 — Cluster pilot #4, 14 November 2026

**Run** `43565156341`, **commit** `df7a4bc`. GitHub Actions, 4 cores / 15 GB.
Six nodes, CockroachDB v25.3.0, `netem` shaping. Gate at N = 200 transactions per
case, 3 ranges touched per transaction. First run of harness pieces 1 and 2
(`scripts/placement_check.py`). Every number below is copied from the job log.

### The gate passes again

| | p50 (ms) | p95 (ms) | stdev (ms) |
|---|---|---|---|
| leaseholders co-located in us-east-1 | 213.8 | 216.0 | 38.3 |
| leaseholders spread across all six regions | 1002.4 | 1580.6 | 298.5 |

**p95 gap 1364.6 ms**, 95% bootstrap CI [1223.5, 1433.1].

### Harness pieces 1 and 2 pass on a real cluster

Read-back tracked every hand-issued move: a lease to another voter, a voter to an
empty region, a split. A lease to a region with no voter was refused by the
database ("lease target replica not found in RangeDescriptor"), as the
catalogue's `move_lease` rule assumes. The executor then ran 15 random legal agent
actions (seed 0); all 15 applied and the cluster matched the simulator's
catalogue after every one.

### Two findings that change the plan

**1. Every range of the harness table had two voters.** Raw `SHOW RANGES` rows
list two stores per range, for example `[1, 5]`. Nothing chose two.
`Claim: the harness table ran at 2 voters per range. Status: numerical.
Access: repository (job log). Not claimed: the cause, or the count on the gate's
own table, which this run did not print.` The likely cause, by reasoning only:
the replicate queue was frozen about ten seconds after `cockroach init`, before
up-replication from one replica had finished. Runs 1 to 3 used the same timing,
hence the correction at the top of this log. Fixed by
`fragalloc.harness.cluster.converge_replication`, which sets `num_replicas`,
waits until every range has exactly that many voters and no learners, then
freezes the rebalancer and reads each setting back (ADR-0015).

**2. Read-back is too slow for the step budget.** Median 5.397 s per read-back
(max 5.842 s, 5 reads); executor step median 16.10 s (max 18.95 s), rising as
the table split, against the 2 to 6 s budget in docs/harness-architecture.md.
`SHOW RANGES ... WITH DETAILS`, the only documented source of the leaseholder,
is documented as costly. Run 5 times it against
`crdb_internal.lease_holder(raw_start_key)` and requires the two to agree
(ADR-0016).

### Status

Pieces 1 and 2: pass, at an unintended replica count and too slowly. Run 5
repeats this at 3 voters (the paper's setting) and 2 voters (the second data
point), set explicitly.


## Training round, 14 November 2026: NOOP fix, and n-step returns

Eight Train agent runs on commit 70553b9: volatility 4.0, 1,000,000 steps,
w_migration 0.30, learner seeds 0 to 3, `n_steps` 1 and 3, evaluated on
held-out seeds 2000 to 2007. **RF 2 and nearest-replica reads**: these predate
ADR-0015 and ADR-0018 and are learner-side evidence, not headline results.
Numbers copied from each run's job summary (`gh run view --log`); imbalance is
not in the summary, so the objective below omits its term.

| seed | n=1 ms | n=1 GB | n=3 ms | n=3 GB |
|---|---|---|---|---|
| 0 | 142.04 | 396.0 | 134.98 | 333.0 |
| 1 | 151.15 | 336.2 | 138.87 | 418.5 |
| 2 | 141.28 | 285.7 | 142.83 | 300.2 |
| 3 | 145.50 | 364.1 | 141.65 | 206.2 |
| mean | 144.99 | 345.5 | 139.58 | 314.5 |

Baselines in the same runs: static 150.12 ms, follow 129.04 ms / 1086.5 GB,
random 151.64 ms / 184.2 GB. The masked agent before the NOOP fix: 144.96 ms,
414 GB (4 seeds).

- **The NOOP fix** (ADR-0013 amendment) left latency where it was (144.99
  against 144.96 ms) and cut data moved by about a sixth (345.5 against 414 GB).
- **n-step 3 against 1**, paired by learner seed: mean difference −5.41 ms
  (sd 5.80), 95% t-interval [−14.63, 3.81], paired t p = 0.16; Wilcoxon
  p = 0.25, which with four pairs cannot go below 0.125. Not distinguishable
  at this sample size. It is better on both latency and data moved in the
  point estimate, and costs nothing, so the RF 3 runs were meant to use n_steps 3.
  **Correction (22 November 2026):** only learner seed 1 (43674067630) did. The
  15 November runs for seeds 2 to 4 (43674455394, 43674558770, 43674597349) ran
  at the workflow default, n_steps 1. They were retrained at n_steps 3 on
  18 November; see "Retrain of learner seeds 2 to 4 at n_steps 3".
- Latency plus migration terms at w = 0.30 (imbalance omitted): n=1 1.502,
  n=3 1.443, follow 1.454, static 1.501. Not a claim of a win: the imbalance
  term is missing and the runs are RF 2.

### RF 3 baselines, both read paths (ADR-0018)

`scripts/run_experiment.py`, RF 3, volatility 4, 200 windows, seeds 2000 to
2007, policies static, random, follow and the new Lion-style co-location
baseline (`policies.LionStylePolicy`). Objective at w = 0.30 by
`score_objective.cost`, imbalance included.

| policy | nearest ms | nearest GB | nearest cost | strong ms | strong cost |
|---|---|---|---|---|---|
| static | 118.81 | 0.0 | 1.241 | 192.11 | 1.959 |
| random | 122.40 | 134.6 | 1.306 | 195.46 | 2.032 |
| follow | 93.50 | 867.7 | 1.148 | 148.81 | 1.712 |
| lion | 106.24 | 28.8 | **1.136** | 179.98 | 1.921 |

GB moved is identical under both read paths (the policies do not see reads
differently). Lion cuts cross-region transactions from 34% to 4% while moving
3% of follow's data; with nearest-replica reads it is the best baseline on the
objective, with strong reads follow is. Lion here omits its workload
prediction and, by design, has no term for client location.

## Run 5 — Cluster pilot #5, 14 November 2026

Five runs on commit 6babfc6 (Actions 43672955396, 43673069841, 43673170009,
43673237944, 43673292953), 4-core runners, RF 3. Four with strong reads, of
which two pinned to 2 CPUs; one with follower reads. A sixth, at RF 2
(43672996178), was still running when this was written. Numbers copied from
the job logs.

### The gate did not run, in any of the five

`converge_replication` timed out: `after 300 s, ranges not at 3 voters:
{74: 2}`. Cause, from the health snapshot taken 35 s after `cockroach init`:
node 1 held 74 replicas and the other five about 15 each, so the balancer was
frozen long before up-replication finished. Re-enabling the replicate queue
later left one node's queue to up-replicate the whole cluster, and range 74,
one of the gate table's ranges, was still at 2 when the wait expired. By the placement check,
five minutes on, every range was at 3. So **the 2 by 2 on N and cores has no
gate numbers yet.** Fixed: the pilot now waits until no range has fewer than 3
voters before freezing, and the timeout is 600 s.

### Pieces 1 to 4 pass on a real cluster

| check | result (range over five runs) |
|---|---|
| read-back and hand moves | pass |
| 15-step executor walk, cluster against the simulator's catalogue | all applied, all agree |
| lease source: DETAILS against the built-in | identical; 5.8 to 8.5 s against 0.87 to 1.42 s |
| executor step | median 2.22 to 3.58 s, maximum 5.56 s (budget 2 to 6 s) |
| driver, 2000 requests at fixed placement | 0 failures, 0 retries, gateways verified |
| episodes (static, follow, lion; 5 windows) | 0 suspect steps, 0 divergent steps |

`SHOW node_id`, `BEGIN TRANSACTION READ ONLY` and
`AS OF SYSTEM TIME follower_read_timestamp()` all work on v25.3.

### The cluster agrees with the simulator's RTT matrix

In run 43672955396 the leases sat in us-west-2 and 67% of requests came from
ap-southeast-1. Reads: p50 166.4 ms, p95 166.7 ms. The simulator's round trip
for that pair is 165 ms. With follower reads the read p50 is 0.65 ms.

### Episodes: five windows, one workload seed, volatility 4

| policy | strong reads, ms (4 runs) | follower reads, ms (1 run) | GB moved |
|---|---|---|---|
| static | 234.7 to 239.3 | 149.1 | 0.0 |
| follow | 145.7 to 148.6 | 98.9 | 19.9 |
| lion | 226.0 to 230.1 | 156.1 | 30.0 |

`Status: numerical. Not claimed:` a ranking. Five windows and one seed; the
ordering (follow well ahead of static, Lion close to static under strong
reads) matches the simulator's 200-window baselines in direction only.
Step time 7.8 to 12.4 s with strong reads, so a 200-window episode is roughly
26 to 41 minutes.

### Cores, from the steps that did run

Pinning all six nodes to 2 of 4 CPUs moved episode latency by under 2%
(static 234.8 against 239.3 ms, follow 146.0 against 146.0). No node averaged
above 20% of one core in any measured phase. At this load the cluster is not
CPU-bound, so the pilot 2 to pilot 3 slowdown is not reproduced here; the gate
re-run settles it.

### N

The p95 standard error never reached the target (42 ms at N = 2000 against
14.4). Latency is multimodal: reads about 166 ms, writes 428 ms, transactions
500 to 930 ms, so the p95 falls between modes. The reward uses the mean, so N
is now chosen on the standard error of the mean, with the p95 error still
reported. The raw latencies are in the run artifact, which could not be
downloaded here, so the mean-based N is read off the next run. A rough figure
from the per-kind summaries: standard deviation near 175 ms, so about 12 ms
at N = 200. `Status: conjectured` until that run.

## Run 5, continued: reruns and the RF 2 run (15 November 2026)

Four reruns on commit 532e3b0 (43677110819, 43677169901, 43677848382,
43677877555) and the RF 2 run from the first batch (43672996178).

- **Up-replication wait works**: every range had at least 3 voters after 43 to
  52 s, before the freeze.
- **The gate still did not run.** `after 600 s, ranges not at 3 voters:
  {74: 5}`. With the split queue frozen, the gate table's first range stays
  joined to the system range before it and keeps that range's five voters.
  Fixed: convergence now enables the split queue as well, and requires two
  consecutive clean polls. `Status: conjectured` until a run confirms it.
- **RF 2 is refused by CockroachDB** (ADR-0015 amendment). All six steps of
  that run failed on the zone configuration.
- **Lease transfers can be refused.** In three of four runs the follow
  heuristic's first action, `MOVE_LEASE(f3, r5)`, was rejected twice running,
  and follow then scored 221.6 to 225.8 ms over five windows instead of 146.1.
  The simulator allows that action. The refusal text was not logged; it is
  now. One run's Lion episode failed in `place` with "trying to add a voter to
  a store that already has a VOTER_FULL", a placement read taken whilst a
  relocation was still landing; `place` now re-reads and retries.
- **N.** Standard error of one step's mean latency at N = 200: 16.8 to 29.2 ms
  across four runs (it depends on where the leases sit). The per-step target
  of 14.4 ms needs N between 300 and 1000. Policies are compared on the mean
  over an episode, and 200 steps divide that error by about 14, to 1.2 to
  2.1 ms. **N = 200 stays** for evaluation; fine-tuning on the cluster would
  see the noisier per-step reward.
- **Cores.** Static episodes: 231.7 to 233.1 ms pinned to 2 CPUs, 232.4 ms on
  all 4. No effect at this load. The gate comparison is still outstanding.

## Training round, 15 November 2026: RF 3, strong reads (n_steps 3 for learner seed 1 only; seeds 2 to 4 ran at n_steps 1 and are superseded)

Four Train agent runs on commit 6babfc6 (43674067630, 43674455394,
43674558770, 43674597349): volatility 4.0, 1,000,000 steps, w_migration 0.30,
`read_consistency = primary_only`, held-out seeds 2000 to 2007. Numbers copied
from each job summary.

| policy | mean ms | GB moved |
|---|---|---|
| agent, four learner seeds | 163.18, 170.73, 162.74, 166.88 (mean 165.88) | 117.8, 278.1, 121.7, 216.7 (mean 183.6) |
| static | 192.11 | 0.0 |
| random | 195.46 | 134.6 |
| follow | 148.81 | 867.7 |
| Lion-style | 179.98 | 28.8 |
| best per window, fixed shards (bound) | 91.02 | 0.0 |

- The agent is 26.2 ms (13.7%) faster than static on every seed's 95%
  interval, 14.1 ms faster than Lion, and 17.1 ms slower than follow whilst
  moving 21% of follow's data.
- Latency plus migration at w = 0.30, imbalance omitted (not in the summary):
  agent 1.686, follow 1.618, Lion 1.804, static 1.921. With the baselines'
  imbalance terms (ADR-0018 table) follow is 1.712; the agent's needs its
  `summary.csv`. `Not claimed:` that the agent beats follow on the objective.
  On these numbers it does not.
- **Training has plateaued, not under-run.** Held-out latency sits between
  about 160 and 190 ms from step 50,000 to 1,000,000 with no downward trend,
  and the best checkpoint fell at steps 60,000, 110,000 and 170,000 in four
  of four runs. More steps are not the lever. The best checkpoint is chosen
  on three evaluation episodes, so the choice itself is noisy.
- 0.0% inapplicable actions on all four (masking); "Nothing" at most 1.2%.

## Run 6 — Cluster pilot, first fully clean run (15 November 2026)

Actions 43751092905, commit 18b0c0f, RF 3, strong reads, 4 cores, N = 200.

| gate arm | p50 ms | p95 ms |
|---|---|---|
| leaseholders co-located (us-east-1) | 293.6 | 441.7 |
| leaseholders spread over six regions | 1059.0 | 1779.5 |

p95 gap 1337.8 ms, 95% CI [1168.5, 1407.8]. Up-replication finished in 49 s;
table convergence took 3 s (the split-queue fix holds). Every harness, driver
and episode check passed; no lease move was refused.

The single-node saturation suggested by pilots 2 and 3 is not reproduced: in
the co-located arm the leaseholder node averaged 15.7% of one core (maximum
26.1%), and the arm's p50 by fifth of the run was 300.1, 290.5, 364.5, 294.9,
294.3 ms, with no drift. Pilots 2 and 3 ran on an under-replicated cluster.

## Cluster evaluation 1 — the trained agent on CockroachDB (15 November 2026)

Actions 43751004009, commit 18b0c0f. Model from Train agent run 43674558770
(simulator: 162.74 ms, 121.7 GB over seeds 2000 to 2007). One 200-window
episode per policy, workload seed 2000, volatility 4, RF 3, strong reads,
N = 200 requests per step, 2 workers per region. Numbers copied from the job
summary. Simulator columns: `run_experiment.py`, same seed and settings.

| policy | cluster ms | simulator ms | GB moved (cluster / sim) | imbalance (cluster / sim) | cluster cost, w = 0.30 |
|---|---|---|---|---|---|
| follow | 167.23 | 148.14 | 771.6 / 771.6 | 1.024 / 1.014 | 1.890 |
| agent | 192.79 | not run for this seed alone | 127.5 / n.a. | 0.801 / n.a. | 2.027 |
| Lion-style | 191.63 | 153.01 | 30.0 / 30.0 | 1.202 / 1.346 | 2.041 |
| static | 206.17 | 182.44 | 0.0 / 0.0 | 0.416 / 0.404 | 2.103 |

`Status: numerical.` One episode per policy and one workload seed, so no
interval across seeds. Within an episode the sampling error of the mean is
about 1 to 2 ms (Run 5), so agent against Lion (1.2 ms) is not a difference;
agent against static (13.4 ms) and against follow (25.6 ms) are.

- **The ranking on the objective carries over**: follow, agent, Lion, static,
  on the cluster as in the simulator.
- **The agent on the cluster** is 13.4 ms (6.5%) faster than static and
  25.6 ms slower than follow, moving 16.5% of follow's data. No action of
  the agent's was refused, and no step was suspect or divergent.
- **The cluster is slower than the model by a steady margin** for the
  policies whose actions all applied: static +23.7 ms (13.0%), follow
  +19.1 ms (12.9%). Data moved matches to the decimal.
- **Lion lost most in transfer** (+38.6 ms): 20 of its 200 actions were
  refused, all lease moves, all with `refusing to transfer lease ... because
  target may need a Raft snapshot: local replica not raft leader`. Lion moves
  a replica and then, in the next window, the lease onto it; CockroachDB will
  not hand a lease to a replica it cannot confirm has caught up. The
  simulator has no such rule. This also explains the refusals follow met in
  Run 5. `Not claimed:` that Lion is worse than the agent on a cluster; a
  Lion that retried a refused lease move would do better than this one.
- Step time 12.9 to 15.2 s; the whole run took 3 h 19 min.

## Volatility sweep at RF 3, strong reads (15 November 2026)

`scripts/run_experiment.py`, commit 18b0c0f, seeds 0 to 7, 200 windows,
`--read-consistency primary_only`, policies static, random, follow, lion,
best. Four runs, one per volatility, under `results/runs/20261116T032622Z-*`;
the table the paper uses is `results/recorded/sweep.csv`. Run in the sandbox,
not on Actions; the simulator is deterministic, so the manifests reproduce it.

| volatility | static | random | follow | Lion | bound | follow GB |
|---|---|---|---|---|---|---|
| 0.5 | 196.8 | 196.4 | 117.0 | 183.0 | 118.7 | 322.5 |
| 1 | 196.3 | 201.6 | 119.8 | 181.7 | 118.0 | 632.6 |
| 2 | 195.5 | 201.6 | 137.4 | 173.3 | 111.5 | 900.2 |
| 4 | 196.1 | 203.0 | 160.4 | 177.8 | 102.8 | 873.7 |

- The shape of the earlier sweep holds: static flat, bound improving, follow
  degrading, the follow-to-bound gap opening from -1.7 to 57.5 ms.
- Follow sits 1.7 ms *below* the bound at volatility 0.5: it moves replicas,
  the bound moves leases only.
- Retired: "at volatility 4 follow is indistinguishable from static under the
  objective". At RF 3 with strong reads, w = 0.30, follow scores 1.824 and
  static 2.002.
- Weight rescoring (paper Table IV): in simulation the agent is the cheapest
  policy for 0.50 < w < 1.82 (imbalance omitted); on the cluster's one seed it
  is never the cheapest (follow below w = 0.71, Lion above).

## Controls for the agent's trade, held-out seeds (16 November 2026)

`scripts/run_experiment.py`, run `20261116T225729Z-f4870a4f-controls-heldout-v4` (committed under `results/runs/`),
held-out seeds 2000 to 2007, volatility 4, 200 windows, `primary_only`.
Two new controls in `fragalloc.policies`: `ThrottledFollowPolicy` (follow
traffic that starts a move only every k windows and always finishes a
two-window relocation) and `ApplicableRandomPolicy` (uniform over applicable,
non-NOOP actions). Tests: `tests/test_control_policies.py`, both mutations
caught.

| policy | mean ms [95% CI] | GB moved | imbalance |
|---|---|---|---|
| follow | 148.81 [143.8, 153.7] | 867.7 | 0.935 |
| follow, every 2 | 157.18 [152.2, 162.0] | 696.3 | 0.907 |
| follow, every 4 | 171.82 [165.5, 178.1] | 405.1 | 0.794 |
| follow, every 8 | 185.84 [179.7, 192.4] | 157.6 | 0.746 |
| static | 192.11 | 0.0 | 0.382 |
| random (all actions) | 195.46 | 134.6 | 0.569 |
| random (applicable only) | 210.76 [206.7, 215.4] | 438.5 | 0.557 |
| agent, four learner seeds (Training round, 15 November) | 165.88 | 183.6 | not recorded |

- **Slowing the heuristic does not reproduce the agent's trade.** Every 4: the
  agent is 5.9 ms faster and moves less than half the data. Every 8: the agent
  is 20.0 ms faster for 26.0 GB more. `Not claimed:` an interval on the
  agent's side; its per-seed rows are in the training artifacts.
- **Undirected movement is harmful, not neutral.** Random over applicable moves
  is 18.7 ms slower than static hashing.
- Baseline rows (static, random, follow, Lion, oracle) reproduce
  `results/recorded/heldout-rf3.csv` exactly.

## Cluster evaluation 2 — workload seeds 2001 to 2003 (16 November 2026)

Actions 43954753671 (2001), 43954879894 (2002), 43954980773 (2003), commit
ac89a12, same model and settings as evaluation 1. All twelve episodes PASS,
no suspect or divergent step. Combined with evaluation 1 in
`results/recorded/cluster-eval.csv`; simulator columns for the baselines from
`run_experiment.py --seeds 3 --seed-start 2001` (sandbox, deterministic).

| seed | follow | agent | static | Lion | cost order (w = 0.30) |
|---|---|---|---|---|---|
| 2000 | 167.23 | 192.79 | 206.17 | 191.63 | follow, agent, Lion, static |
| 2001 | 175.11 | 203.60 | 234.44 | 276.40 | follow, agent, static, Lion |
| 2002 | 160.72 | 173.54 | 213.32 | 234.12 | follow, agent, static, Lion |
| 2003 | 172.86 | 199.49 | 226.82 | 204.89 | follow, agent, Lion, static |

`Status: numerical.` Four workload seeds, one learner seed.

- Follow cheapest and agent second on every seed. Agent faster than static on
  every seed (13.4 to 39.8 ms, mean 27.8 ms, 12.6%), slower than follow on
  every seed (12.8 to 28.5 ms), moving 14% of follow's data.
- Simulator offset, cluster minus simulator: static +22.0 to +33.7 ms (13.7%
  mean), follow +18.8 to +21.7 ms (13.5%), Lion +38.6 to +53.5 ms (23.8%).
  The per-seed order of the three baselines matches the simulator on every seed.
- Lion's extra loss is not explained by refusals: 0 refused on seed 2001,
  where its loss is largest. Concentration (imbalance 1.24) is a hypothesis.
- Refusals on 2002 and 2003 were in follow's episodes (6 and 4), which is why
  its GB moved there is below the simulator's (820.1 vs 840.2; 857.3 vs 878.0).
- Weight rescoring on the four-seed means: follow cheapest below w = 0.63,
  agent above (until static at w = 3.9); Lion never. Per-seed crossing 0.36 to
  0.73.
- Retired: "agent and Lion-style cannot be separated" (seed 2000 only).

## Agent numbers recovered from the archived artifacts (16 November 2026)

The nine Actions runs behind the paper were downloaded with `gh run download`
into `results/archive/` (55 MB). The four training runs' held-out
`summary.csv` files supply what the job summaries lacked:

- Agent imbalance on seeds 2000 to 2007, per learner seed: 0.888, 0.825,
  0.934, 0.923 (mean 0.893). Baselines on the same seeds (rerun 16 Nov):
  static 0.382, follow 0.935, Lion 1.170.
- Table IV's simulator rows now use the full objective. At w = 0.30 the agents
  score 1.738 to 1.832 against follow's 1.712. The agent is cheapest in
  simulation for 0.49 < w < 2.18 (was 0.50 to 1.82 with imbalance omitted).
- The cluster model (learner seed 3) in simulation on seeds 2000 to 2003:
  161.82, 172.05, 145.98, 168.16 ms (mean 162.0). Cluster minus simulator:
  +27.6 to +31.6 ms, 18.7% on average, between the baselines' 14% and Lion's
  24%.

## Exact per-window oracle (17 November 2026)

The greedy "per-window oracle" (each primary to its demand-weighted nearest
region, shard by shard) is replaced by an exhaustive search over all 6^6
primary assignments with followers nearest each primary
(`src/fragalloc/oracle.py`). With strong reads only two-phase commit couples
shards, so the search is exact: a true lower bound on any placement of the
starting shards. `tests/test_oracle.py` checks it against `cost.evaluate` on
sampled assignments (catches a planted error in the commit term and in the
follower wait), against 300 random placements, and against the greedy rule.

Sweep rerun (`results/runs/20261117T042521Z-*`); policies unchanged to the
digit, oracle only:

| volatility | old oracle | exact oracle | follow | gap (95% paired CI) |
|---|---|---|---|---|
| 0.5 | 118.7 | 100.1 | 117.0 | 16.9 [13.6, 20.5] |
| 1 | 118.0 | 99.3 | 119.8 | 20.4 [16.5, 24.5] |
| 2 | 111.5 | 93.4 | 137.4 | 43.9 [37.8, 50.1] |
| 4 | 102.8 | 85.0 | 160.4 | 75.4 [70.2, 82.9] |

Held-out seeds 2000 to 2007: oracle 76.47 ms (was 91.02).

- Retired: "under slow drift follow is within 2 ms of / below the oracle" and
  "the oracle is not a minimum". Follow is 16.9 ms (14%) above a true bound at
  volatility 0.5; the gap still grows with volatility.
- Also in this change: splitting claim narrowed (no split-disabled agent was
  trained), SLOG and the two masking papers cited, simulator's instant
  migration and split renumbering added to threats to validity.

## Trade-off figure, ablation sentence and tail latency (17 November 2026)

No new runs. From existing evidence:

- `results/recorded/tradeoff.csv` and `paper/figures/ccgrid/tradeoff.png`
  (Fig. 3): latency against data moved, simulator and cluster. Every learner
  seed sits below the line traced by follow throttled to every 2, 4, 8 windows.
- Ablations in Section III, from ADR-0013 (unmasked: 79.9 to 89.8%
  inapplicable, uniform policy 80.4%) and the 14 November round (n = 3 vs 1:
  -5.41 ms, paired 95% t-interval [-14.63, 3.81], RF 2).
- Tails. Simulator, held-out seeds, mean per-window p95 (`mean_tail_latency_ms`
  in the archived Train summaries): agents 528.87, 558.10, 517.27, 540.23;
  follow 517.05; Lion 513.97; static 622.71. Cluster, mean per-step p95 from
  the archived step CSVs, four seeds: follow 552.1, agent 618.2, static 689.8,
  Lion 698.7; agent below static on every seed. Step-CSV means reproduce the
  recorded cluster means to the hundredth on all sixteen episodes.

## Agents at volatility 2, unchanged (17 November 2026)

The four archived best models (trained at volatility 4) run at volatility 2
on held-out seeds 2000 to 2007, `primary_only`, on Tino's laptop
(`results/runs/20261117T051144Z-1ead496b-gen-v2-*`,
`results/recorded/generalization-v2.csv`). Reproduction check first: the same
code and the learner-seed-2 model at volatility 4 give 162.74 ms / 121.67 GB,
the recorded figures exactly.

| policy | ms | GB | imbalance | mean p95 |
|---|---|---|---|---|
| agents (4 learner seeds) | 170.50, 166.47, 166.40, 167.53 (mean 167.73) | 127.0, 252.6, 100.8, 368.4 | 0.82 to 0.97 | 532 to 572 |
| follow | 126.93 | 877.4 | 0.888 | 458.0 |
| Lion-style | 177.24 | 25.0 | 1.075 | 517.4 |
| static | 192.83 | 0.0 | 0.333 | 631.4 |
| oracle | 88.56 | | | |

`Status: numerical.` The agent holds its latency (167.7 against 165.9 at
volatility 4) and stays ahead of static and Lion-style, but follow improves
under slower drift and leads by 41 ms. The trained policy does not adapt its
trade to the slower workload. Not claimed: anything about an agent trained at
volatility 2.

## Second in-project review: findings checked and acted on (17 November 2026)

An adversarial reading by a separate AI session (not peer review) of
Sections I to IV-D. Every finding below was checked against the code or the
archived runs before the paper changed.

- **Splitting and the data saving.** Confirmed: agents finish with 12.4 to
  19.8 shards (archived Train summaries), their replica moves carry 1.9 to
  6.0 GB against 10 GB for fixed-shard policies. New control: follow,
  throttled follow, Lion and static started on 12 and 20 equal shards
  (`results/runs/20261117T054022Z-*-presplit{12,20}-heldout-v4`). Follow:
  177.49 ms / 448.8 GB (12 shards), 197.40 ms / 257.6 GB (20 shards); static
  212.75 and 229.13 ms. Even splitting makes every fixed policy slower and
  does not reproduce the agent's 165.9 ms / 183.6 GB.
- **Lease churn.** Confirmed from the cluster step CSVs: agent 131 to 188 lease
  moves per episode, 36 to 81 of them A-B-A returns; follow 111 to 122 and
  none; Lion 14 to 41.
- **Intervals** (paired by workload seed, mean of the four agents, percentile
  bootstrap as in `run_experiment.bootstrap_ci`): agent minus static -26.23
  [-31.05, -20.78]; minus follow 17.07 [11.12, 22.49]; minus Lion -14.10
  [-30.89, 2.53] (includes zero: "faster than Lion" withdrawn as a firm claim);
  minus follow every 4 -5.94 [-12.41, 0.69]; minus follow every 8 -19.96
  [-27.46, -12.62]; objective cost minus follow +0.064 [0.004, 0.115].
  Per-learner crossing weights against follow: 0.37, 0.71, 0.37, 0.55.
- **Oracle wording.** The gap is now called an upper bound on the room for a
  policy, and the "within 15%" line corrected (16.9% above the oracle).
  Oracle held-out run committed: `20261117T042521Z-f4870a4f-heldout-oracle`.
- **Model vs CockroachDB commit.** Disclosed in threats: the model charges two
  rounds from a participant coordinator; CockroachDB uses gateway coordination
  and parallel commits.
- Abstract premise reworded (CockroachDB rebalances by load); "transaction
  latency" corrected to request latency; reproducibility statement corrected;
  Lion idle share 88.5% not "90 to 95%"; related work scoped, Hilprecht et al.
  (SIGMOD 2020) and DynaMast (ICDE 2020) added from Crossref metadata.
- Note on numbering: the paper's "learner seed 3" is the code's seed 2 (run
  43674558770); the paper counts from 1.
- Not acted on: a forecast-driven heuristic and a geography-aware Lion (new
  baselines, not wording); Volley, P-Store, Squall, Detock, Tuba (unverified).

## Cluster: second agent and CockroachDB; agents trained at w = 0.6 (17 November 2026)

Cluster runs 44021436487 (2000), 44021534976 (2001), 44021600636 (2002),
44021771876 (2003), commit 153f6b8, `policies: agent crdb`, model 43674067630
(learner seed 1). Training runs 44018419041 (seed 0) and 44018524015 (seed 2),
commit 9d5de71, `W_MIGRATION: 0.6`. Numbers copied from the job summaries;
recorded in `results/recorded/cluster-eval.csv` and `tradeoff.csv`.

- **Second agent (learner seed 1).** 202.39 / 202.52 / 190.53 / 198.00 ms
  (mean 198.36), p95 615 / 667 / 548 / 620, GB 128.7 / 62.1 / 38.7 / 89.3,
  cost 2.115 / 2.110 / 1.983 / 2.074. Slower than follow on every seed (25.1
  to 35.2 ms), faster than static on every seed (3.8 to 31.9, mean 21.8,
  9.9%). On seed 2000 its cost is above static (2.103) and Lion (2.041).
  Offset from its simulator latency (169.00 / 166.21 / 153.91 / 175.45, from
  the archived summary.csv): 33.4 / 36.3 / 36.6 / 22.6 ms, 19.6%.
- **Refusals.** 120 / 108 / 134 / 1 of its 200 actions refused ("target may
  need a Raft snapshot"); 109 / 86 / 104 / 0 repeat the refused action of the
  previous window; longest run 43 / 18 / 43 / 1. Counted from the step lines
  of the logs (agent episode only). Tech-debt 18.
- **CockroachDB (ADR-0021).** 209.07 / 205.70 / 226.57 ms on 2000 / 2002 /
  2003, GB 0, lease changes 15 / 8 / 2, cost 2.156 / 2.108 / 2.320. Seed 2001
  failed at reset (`PlacementError`, replicas [1, 2, 5] for [1, 2, 3]),
  tech-debt 17. Rerun alone as 44160407645 (commit 4334e5d): 248.46 ms,
  p95 827.3, GB 0, lease changes 9, imbalance 0.467, cost 2.531, divergent
  7. Four seeds: 222.45 ms (2.3 above static), p95 694, imbalance 0.542,
  cost 2.279.
- **w = 0.6 training.** Held-out (seeds 2000 to 2007, volatility 4): learner
  seed 1 169.46 ms [163.77, 174.71], 181.3 GB; learner seed 3 170.61 ms
  [165.98, 176.21], 224.5 GB. Same seeds at w = 0.30: 163.18 / 117.8 and
  162.74 / 121.7. Higher weight, more movement and higher latency; two runs
  do not separate this from run spread (118 to 278 GB at w = 0.30). Cost at
  w = 0.6 (imbalance 0.735 / 0.874 from the archived summary.csv): 1.823 /
  1.861 against follow 1.842 (paired diffs -0.019 [-0.067, 0.028], +0.019
  [-0.026, 0.066]) and against the w = 0.30 agents of the same learner seeds,
  1.756 / 1.757 (+0.066 [0.014, 0.114], +0.103 [0.052, 0.155]). Recorded in
  `results/recorded/w06.csv`.
- Paper: Table V gains Agent 1 and CockroachDB rows; Q5 gains two
  paragraphs; weight analysis reports the trained w = 0.6 agents; abstract,
  introduction, threats and conclusion follow.

## Archive trimmed (17 November 2026)

The cluster artifacts of runs 43954753671, 43954879894, 43954980773 and
44021436487 to 44021771876 carried a copy of the checked-out `results/`
(recorded tables, runs and, for the 4402 runs, the whole archive), about
55 MB each. Those nested copies are removed; each run keeps its own episode
CSV/JSON, logs and health files. `cluster-eval.yml` now uploads only
`results/*.csv` and `results/*.json`. `agent-runs.csv`, `baselines-heldout.csv`,
`score_objective.py` and `plot_agent_frontier.py` are marked superseded (early
round, commit f459c44; not used by the paper).

## Retrain of learner seeds 2 to 4 at n_steps 3 (18 November 2026; recorded 22 November)

The 15 November Train runs for learner seeds 2 to 4 (43674455394, 43674558770,
43674597349) used n_steps 1, the workflow default, although the paper and this
log said n_steps 3; only seed 1 (43674067630) used 3. Seeds 2 to 4 were
retrained on commit 4e0b643 (training code identical to 6babfc6 apart from the
n_steps input): 44223156822, 44223258603, 44223466130. All four learner seeds
are now n_steps 3, volatility 4.0, 1,000,000 steps, w_migration 0.30,
primary_only, held-out seeds 2000 to 2007. The baselines are identical to before.

| learner seed | run | ms | GB | imbalance | mean p95 | best checkpoint |
|---|---|---|---|---|---|---|
| 1 | 43674067630 | 163.18 | 117.8 | 0.889 | 528.9 | 900,000 |
| 2 | 44223156822 | 164.36 | 186.9 | 0.918 | 528.2 | 580,000 |
| 3 | 44223258603 | 168.50 | 139.6 | 0.855 | 532.4 | 40,000 |
| 4 | 44223466130 | 166.58 | 250.8 | 0.971 | 525.5 | 810,000 |

- Four-agent mean 165.66 ms and 173.8 GB. Against static: 26.5 ms faster
  (13.8%) [21.3, 31.2]. Against follow: 16.8 ms slower [11.3, 22.6], moving 20%
  of its data. Against Lion-style: 14.3 ms faster [-1.9, 30.7]. All paired
  bootstrap intervals over workload seeds (bootstrap_ci, 10,000 reps, seed 12345).
- Objective cost at w = 0.30: agents 1.738 to 1.801, follow 1.712, mean
  difference +0.062 [0.006, 0.118]. The agents' mean is cheapest for w in
  [0.48, 2.34]. Per learner seed the follow crossing is 0.37 to 0.59.
- n_steps 3 minus n_steps 1, same code seeds, RF 3: -6.4, +5.8 and -0.3 ms
  (mean -0.3 [-3.0, 2.3]). No measurable effect under the reported protocol.
- w = 0.6 against w = 0.30 at w = 0.6: seed 1 +0.066 [0.014, 0.114]; seed 3
  +0.048 [-0.033, 0.117], no longer distinguishable from zero.
- Validation (seeds 1000 to 1002) after step 50,000: 158 to 202 ms, drifting
  down by 0.2 to 1.3 ms per 100,000 steps. The earlier "plateaued, not
  under-run" note no longer holds for this round.
- Volatility 2, unchanged agents: 170.50 (seed 1, existing run), 167.40, 168.52,
  170.09 ms; 127 to 252 GB. Follow is 126.93 ms, 42 ms ahead.
- `Not claimed:` that three-step returns help, or that seed 3's step-40,000
  checkpoint is representative. The cluster agent 3 rows predate this
  retrain and are pending a cluster rerun.
- Volatility 2 (agents trained at 4, run unchanged): seeds 2 to 4 rerun with the
  retrained models, results/runs/20261123T0358*-gen-v2-<run>: 167.40, 168.52,
  170.09 ms; with seed 1 (170.50) mean 169.13 ms, follow 126.93 (42.2 ms ahead).
  Recorded in results/recorded/generalization-v2.csv.

## Cluster: retrained agent 3 with a same-job static control (23 November 2026)

Actions 45110441027 (2000), 45110634600 (2001), 45110678608 (2002),
45110817319 (2003). Policies `agent static`. Model from Train agent run
44223258603 (learner seed 3, n_steps 3, checkpoint step 40,000), run
unchanged. Volatility 4, RF 3, strong reads, N = 200, 200 windows. Checkout
commit aa75491 as printed by the jobs (local aa75491; reconcile). Numbers
copied from each job summary. The per-step lines are in the job logs; the
episode CSVs are still to be archived.

| seed | agent ms | GB | imbalance | cost | p95 | lease changes | refused | static_ctl ms | sim ms (agent) |
|---|---|---|---|---|---|---|---|---|---|
| 2000 | 195.66 | 100.1 | 1.016 | 2.073 | 601.4 | 186 | 0 | 206.11 | 168.63 |
| 2001 | 215.48 | 120.5 | 0.781 | 2.251 | 726.1 | 170 | 17 | 235.36 | 176.23 |
| 2002 | 175.18 | 49.9 | 0.870 | 1.846 | 517.1 | 193 | 0 | 212.28 | 155.22 |
| 2003 | 213.74 | 745.1 | 0.661 | 2.315 | 668.0 | 125 | 0 | 225.13 | 176.81 |

- The same-job static control is within 1.7 ms of the original static
  episodes on every seed, so cross-job comparisons with the baselines hold for
  this agent.
- Means: 200.0 ms, 253.9 GB, imbalance 0.83, cost 2.121. Against static:
  20.2 ms faster (9.2%); against follow: 31.0 ms slower, moving 31% of its
  data. Simulator offset 18.0% (per-seed mean).
- Second place by cost: Lion-style (2000), agent 1 (2001, 2003), agent 3
  (2002). Agent 3 is fifth of six on 2003.
- Seed 2003: 745 GB on the cluster against 302 GB in simulation (74 replica
  moves against 30). Seed 2001: 17 lease moves refused, reason "local replica
  not raft leader", target n1.
- Lease reversals (same shard, three consecutive windows): 112, 99, 175, 61,
  parsed from the job logs.
- Cluster weight analysis with this agent: follow cheapest to w = 1.04,
  agent 3 to 1.26, static beyond.
- The one-step agent 3 rows (43674558770) are kept in cluster-eval.csv as
  `agent_n1` and are no longer used by the paper.
- `Not claimed:` that agent 3's seed-2003 behaviour is understood; it is
  reported as observed.

## A rule that knows the price of movement beats every trained agent (22 December 2026)

The paper's threats section says no rule that weighs the saving of a move
against its charge was tested, "so we have not shown that the agent's trade
needs learning". Two such rules were added (`CostAwarePolicy`,
`PricedFollowPolicy`), given the reward's own weights. Each has one parameter,
the number of windows `h` a saving is assumed to last. It was chosen on
validation seeds 1000 to 1007 at w = 0.30: h = 0.25, the smallest tried.

At that setting the rule moved no data on any seed. It only moves leases, to
whichever of a shard's three existing replicas is best now.

| Volatility 4, simulator | Seeds 2000-2007: ms / GB / cost | Fresh seeds 3000-3015: ms / GB / cost |
|---|---|---|
| Cost-aware, h = 0.25 (selected) | 132.2 / 0 / 1.387 | 137.5 / 0 / 1.439 |
| Cost-aware, h = 1 | 134.2 / 110 / 1.432 | 135.9 / 102 / 1.447 |
| Priced follow, h = 1 (follow's signal only) | 135.0 / 18 / 1.418 | 140.6 / 16 / 1.470 |
| Follow traffic | 148.8 / 868 / 1.712 | 154.9 / 880 / 1.770 |
| Agents, mean of four | 165.7 / 174 / 1.773 | 167.3 / 186 / 1.793 |
| Static hash | 192.1 / 0 / 1.959 | 197.5 / 0 / 2.012 |

Paired over fresh seeds, the selected rule is 29.8 ms faster than the mean of
the agents (95% bootstrap [27.4, 32.5]) and costs 0.354 less ([0.330, 0.380]).
It is below the best of the four agents on all 24 held-out and fresh seeds, on
latency and on cost. The four agents, static, follow and Lion-style rows on
2000 to 2007 reproduce `heldout-rf3.csv`, so the harness is unchanged.

What it does and does not show:

- On this setup the DQN has not learned anything a one-line rule misses.
- It is not only access to the cost model: priced follow sees what follow sees.
- Moving data does pay under slow drift. Follow traffic beats the selected rule
  by 18.7 ms at volatility 0.5 and 16.2 ms at 1, ties at 2 and loses at 4
  (seeds 0 to 7), though h was tuned at volatility 4 only.
- Splitting did not help the rule: the split variants scored worse at every h
  from 1 to 12 on validation. That is a verdict on this rule's splits only.
- Simulator only. CockroachDB refuses some lease moves, and lease moves are free
  in the objective; 76% of the rule's windows move one. It has not run on the
  cluster.

Per-seed rows: `results/recorded/cost-aware.csv`. Policies: `aware0.25`,
`aware1`, `priced1` in `scripts/run_experiment.py`.

`--mask-splits` was added to `scripts/train.py` for the splitting ablation,
reported in the last entry below.

## An agent that learns from look-ahead beats the rule (22 December 2026)

The question left by the entry above was whether learning adds anything to a
rule that knows the price of movement.

**DQN started from the rule: no.** Setting `prior_horizon` in the agent config gives the DQN the
priced-follow rule as its starting point. It scored 1.452 on validation before
training and between about 1.58 and 1.81 at later evaluations, over 300,000
steps. The best checkpoint was the untrained one.

**Look-ahead: yes.** `fragalloc.agent.lookahead` measures, in the simulator,
what each action saves over the next windows if the priced-follow rule plays
the rest, and fits a network to those savings. It scores each action from that
action's own features. The policy is the mean of three networks, with a margin
that a copy or a split must clear. The future is read for training labels only.

How it was chosen, validation seeds only (1000 to 1015, w = 0.30, volatility 4;
the cost-aware rule scores 1.414 there):

| Round | Labelled states | Look-ahead | Best margin | Cost |
|---|---|---|---|---|
| A, training seeds 0-63 | 34,947 | 6 windows | 0.2 | 1.381 |
| B, training seeds 0-63 | 11,841 | 10 windows | 0.3 | 1.385 |
| C, B plus states from B's agent | 22,266 | 10 windows | 0.5 | 1.368 |
| D, C plus training seeds 10000-19999 | 46,892 | 10 windows | 0.5 | 1.362 |

The rule was given the same margin, over horizons 1 to 8, and did not improve.
Agent D was fixed before any run on the test seeds.

Test, seeds 4000 to 4031, run once. Cost, with latency in ms and GB moved:

| Volatility | Look-ahead agent | Cost-aware rule | Follow traffic | DQN agents, mean of four |
|---|---|---|---|---|
| 4 | **1.375** (128.6, 89) | 1.447 (138.3, 0) | 1.755 (153.2, 882) | 1.811 (169.4, 190) |
| 2 | **1.384** (129.7, 104) | 1.417 (135.7, 0) | 1.535 (131.9, 882) | 1.800 (168.4, 193) |
| 1 | 1.386 (130.5, 79) | 1.423 (136.4, 0) | **1.336** (116.7, 608) | 1.799 (168.6, 201) |
| 0.5 | 1.386 (131.0, 52) | 1.423 (136.5, 0) | **1.270** (114.9, 306) | 1.784 (167.7, 175) |

At volatility 4 the agent costs 0.072 less than the rule (95% bootstrap [0.057,
0.088]) and is 9.7 ms faster ([8.2, 11.3]), lower on 32 of 32 seeds on both.
At 2, 1 and 0.5 its cost is lower on 28, 27 and 25 of 32.

What it does and does not show:

- Learning adds to the rule here, by about 5% of cost. It is a modest gain.
- The comparison with DQN changes three things at once: the training signal,
  the network's inputs and the use of the cost model. It does not isolate one.
- It does not adapt to slow drift. Follow traffic wins at volatility 1 and 0.5,
  where the agent, trained at 4 only, moves too little.
- It never split a shard in any of the 128 test episodes. With hindsight a
  split was the single best action in 8% to 10% of labelled states, so splits
  have some value, but no policy here has learned to collect it.
- Simulator only. The cluster runs are prepared (`aware` and `lookahead` in
  `cluster_episode.py`) and have not been made.
- The published weights came from time-limited data collection, so
  `scripts/train_lookahead.py` repeats the method, not the exact weights.

Per-seed rows: `results/recorded/lookahead-test.csv`. Weights:
`results/recorded/lookahead-v4.npz`.

## Taking splits away makes the DQN agent better (22 December 2026)

Four DQN agents were trained with `--mask-splits`, training seeds 0 to 3, one
million steps each. The recorded configurations show no other difference in
settings from the four published agents. Both sets were then run on seeds 4000
to 4031, volatility 4, w = 0.30. A third arm runs the published agents with
splits blocked at test time only.

| Agents, mean of four | Latency | Data moved | Cost | Shards at the end |
|---|---|---|---|---|
| Published, splits allowed | 169.4 ms | 190 GB | 1.811 | 17.1 |
| Published, splits blocked at test time | 164.9 ms | 652 GB | 1.834 | 6 |
| Trained without splits | 150.3 ms | 287 GB | 1.633 | 6 |

Trained without splits, the agents cost 0.179 less (95% bootstrap over workload
seeds [0.157, 0.199]) and are 19.2 ms faster ([17.0, 21.2]), faster on 32 of 32
seeds. The worst no-split agent (1.664) beats the best published one (1.791).
They still lose to the cost-aware rule (1.447, 138.3 ms) on every seed.

What it does and does not show:

- In this setup the option to split hurts the DQN agent. Blocking splits only
  at test time does not recover the gain, so most of it comes from training.
- It does not show that splitting is useless. The simulator allows one action
  per window, so more shards take longer to place, and hindsight labels still
  found a split best in 8% to 10% of states.
- Why training suffers was not tested. More shards to place and a larger set
  of actions are both plausible.
- Splitting does save data movement (190 GB against 287 GB), at a cost in
  latency that outweighs it under this objective.
- Four training seeds per arm, one volatility, simulator only. The interval
  covers workload seeds, not training seeds.

Per-seed rows: `results/recorded/no-split-test.csv`. The models (20 MB) are
kept outside the repository.

## The look-ahead agent and the cost-aware rule on CockroachDB (22 December 2026)

Workload seeds 2000 to 2003, 200 windows each, volatility 4, w = 0.30, all four
policies in the same job. Actions runs 51146354318, 51146360851, 51146366927
and 51146372612. No step was suspect or divergent.

| Policy | Latency | Data moved | Cost | Refused actions |
|---|---|---|---|---|
| Look-ahead agent (volatility 4) | 172.1 ms | 92.5 GB | 1.807 | 58 / 54 / 7 / 119 |
| Cost-aware rule | 178.2 ms | 0 GB | 1.848 | 63 / 46 / 76 / 126 |
| Static | 220.9 ms | 0 GB | 2.251 | 0 |

- Both cost less than static on all four seeds. Against each other they split
  the seeds two to two, so the simulator's 32 of 32 does not carry over.
- Follow traffic, from the November jobs, averages 1.910 and is best of all on
  seed 2003 (1.949 against 2.084 and 2.220). It ran in other jobs.
- **Refusals.** 549 of the 1,600 actions chosen by these two policies, every
  one a lease move with "local replica not raft leader". They come from one to
  four shards per episode, 14 in all. Nine of the 14 never had another lease
  move accepted before the episode ended, and two more were accepted briefly
  and then refused again.
- Source of the refusal: v25.3.0 `replica_range_lease.go` lets only a
  leaseholder that is also the Raft leader move its lease, and retries for
  about 6 s. `replica_raft.go` moves leadership to the leaseholder only once it
  has caught up on the log. Why it stays behind here was not measured.
- Two remedies to be tested on tuning seeds 1000 and 1001: `-wait` closes all
  lease moves of a refused shard for eight windows; `-wake` also sends light
  writes to the shard and retries.

## Plan for the adaptive agent's test, written before it was run (22 December 2026)

The adaptive agent (`results/recorded/lookahead-adaptive.npz`) is fixed: six
networks from two rounds of 16,000 states each, volatility drawn from 0.4 to 5
and the migration weight from 0.1 to 1.5, look-ahead 24 windows. The gain it
requires before it copies or splits is 0.7 times the share of demand that moved
in the last eight windows (0.5, 0.7 and 0.9 tried on seeds 1000 to 1015).
Seeds 5000 to 5031 have not been used. They are run once and reported either way.

1. Adaptive agent against the rule that did best on the tuning seeds at each
   volatility: `aware16s` at 0.5 (the only one that splits), `aware32` at 1,
   `aware2` at 2, `aware0.25` at 4. The rule is told which volatility it faces;
   the agent is not. This favours the rule.
2. Adaptive agent against itself with splits blocked, at volatility 0.5 and 1:
   does splitting pay?
3. At volatility 4, with one thing changed at a time (commit from the gateway,
   copies that take three windows, migration weight 0.1 and 1.0): adaptive agent
   against `aware0.25` and follow traffic.
4. Published DQN agents at every volatility, for the paper's own comparison.

Intervals: 95% bootstrap over workload seeds of the paired difference.

## The adaptive agent's test: one agent for slow and fast drift, and splitting pays when drift is slow (22 December 2026)

Seeds 5000 to 5031, run once, as planned above. Mean cost, w = 0.30:

| Volatility | Adaptive agent | Same, splits blocked | Best tuned rule | Follow | Volatility-4 agent | DQN, mean of 4 |
|---|---|---|---|---|---|---|
| 0.5 | 1.142 | 1.210 | 1.183 (`aware16s`) | 1.296 | 1.394 | 1.791 |
| 1 | 1.202 | 1.264 | 1.317 (`aware32`) | 1.357 | 1.396 | 1.802 |
| 2 | 1.350 | 1.379 | 1.416 (`aware2`) | 1.542 | 1.389 | 1.798 |
| 4 | 1.395 | 1.399 | 1.443 (`aware0.25`) | 1.761 | 1.389 | 1.812 |

- **Against the rule tuned for each volatility:** -0.040 [-0.057, -0.026],
  -0.114 [-0.133, -0.096], -0.066 [-0.079, -0.052], -0.048 [-0.065, -0.032];
  lower on 25, 32, 30 and 27 of 32 seeds. The agent is not told the volatility.
- **Splitting:** allowing splits lowers cost by 0.068 [0.048, 0.089] (5.6%) at
  volatility 0.5, 0.061 [0.044, 0.079] at 1 and 0.028 [0.013, 0.045] at 2, and
  by 0.004 at 4, where the agent hardly splits. It ends with 15.2, 10.6, 7.9
  and 6.2 shards.
- **At volatility 4** it is level with the agent trained there (+0.005
  [-0.008, 0.020]), so covering slow drift cost nothing measurable.

One thing changed at a time, volatility 4 (adaptive / `aware0.25` / follow):

| Change | Cost | Agent minus rule |
|---|---|---|
| Commit from the gateway | 1.328 / 1.373 / 1.681 | -0.045 [-0.058, -0.032] |
| Copies take three windows | 1.400 / 1.443 / 1.950 | -0.043 [-0.058, -0.029] |
| Migration weight 0.1 | 1.371 / 1.439 / 1.671 | -0.068 [-0.082, -0.054] |
| Migration weight 1.0 | 1.399 / 1.443 / 2.074 | -0.044 [-0.058, -0.030] |

**A price on lease moves.** The agent makes 12 to 28 more lease moves per episode
than the tuned rule. At volatility 4 it stays ahead unless each extra move costs
more than 51 ms on the mean latency of one window (57 to 82 ms at the others).

Limits: simulator only; one training run of the method (six networks, two
rounds), so there is no interval over training seeds; the margin was chosen on
seeds 1000 to 1015; the rule's horizon was tuned at each volatility but not at
each migration weight in the test (0.25 was best of 0.25, 1 and 2 at both
weights on tuning seeds). Per-seed rows: `results/recorded/adaptive-test.csv`.

## Why CockroachDB refused lease moves, and the setting that prevents it (22 December 2026)

Tuning seeds 1000 and 1001, volatility 4, cost-aware rule, 200 windows.

| Setting | Handling of a refusal | Refused (1000 / 1001) | Latency | Cost |
|---|---|---|---|---|
| Default | none | 69 / 84 | 153.9 / 179.0 ms | 1.618 / 1.851 |
| Default | shard skipped for 8 windows | 24 / 31 | 148.0 / 172.3 ms | 1.555 / 1.784 |
| Default | skipped, and retried after light writes | 10 / 27 | 141.6 / 175.6 ms | 1.495 / 1.816 |
| `kv.raft.leader_fortification.fraction_enabled = 0` | none | - / 0 | - / 154.4 ms | - / 1.607 |
| `kv.lease.expiration_leases_only.enabled = true` | none | - / 0 | - / 154.0 ms | - / 1.603 |

Actions runs 51200759946, 51200773248, 51232376851, 51232396402.

- With leader leases off (either setting) nothing was refused, on the one seed
  tried, and the rule ran 25 ms faster on it. The refusals therefore come with
  CockroachDB v25.3's leader leases under this latency, not with lease moves as
  such. Why leadership fails to follow the lease was not established.
- Repeatability: four episodes with no refusals and the same actions gave
  153.92 to 154.37 ms, so one episode's noise is well under 1 ms here.
- Results at the default setting stand as measured, and are reported as such.

## Plan for the wider cluster comparison, written before it was run (22 December 2026)

Leader fortification off for every policy. Seeds 5000 to 5007, 200 windows, every
job with its own static control. Volatility 4: static, follow, `aware`,
`adaptive`; and static, `dqn1` to `dqn4`. Volatility 1: static, follow, `aware32`,
`adaptive`, `adaptive-nosplit`. Questions: does the adaptive agent beat the tuned
rule on the database, and does splitting pay there at volatility 1? Reported
either way, with paired bootstrap intervals over the eight workload seeds.

## Correction to the description of the look-ahead method, and one further round (23 December 2026)

Earlier drafts called the method approximate policy iteration. It is not: the
look-ahead is always played by the fixed priced-follow rule, and only the states
come from the learned policy. That is AggreVaTe (Ross and Bagnell, 2014). No
number changes. The step it leaves out, letting the learned policy play the
look-ahead, is the improvement step of expert iteration (Anthony et al., 2017).

Plan, written before it was run. First measure whether there is room: on states
from tuning workloads, relabel the few actions the agent rates highest with the
agent itself playing the look-ahead, and see how much its own choice loses to
the best of them. A label costs about 60 times more than with the rule, hence
the short list. Train a further round only if the room is worth having. Judge it
on seeds 1000 to 1015, and test it on seeds not used before. The agent already
tested on seeds 5000 to 5031 stays the reported one unless that test favors the
new one.

## Plan for the repeat trainings, written before they were tested (23 December 2026)

The adaptive agent was trained twice more from scratch with new seeds for the
workloads, states and networks (`rep2`, `rep3`): same recipe, same 0.7 margin
per unit of demand shift, nothing re-tuned. All three trainings, each also with
splits blocked, and the rule tuned for each volatility then play seeds 6000 to
6031, which nothing has used, at volatility 0.5, 1, 2 and 4. Every training is
reported, whatever the outcome.

## Three trainings of the adaptive agent give the same result (23 December 2026)

Seeds 6000 to 6031, run once, as planned above. Mean cost, w = 0.30
(`results/recorded/repeat-trainings-test.csv`; `rep1` is the reported agent):

| Volatility | rep1 | rep2 | rep3 | Splits blocked (same order) | Tuned rule | Follow |
|---|---|---|---|---|---|---|
| 0.5 | 1.135 | 1.139 | 1.135 | 1.206 / 1.212 / 1.204 | 1.172 | 1.313 |
| 1 | 1.200 | 1.199 | 1.204 | 1.264 / 1.263 / 1.260 | 1.303 | 1.379 |
| 2 | 1.347 | 1.338 | 1.322 | 1.375 / 1.370 / 1.353 | 1.415 | 1.557 |
| 4 | 1.382 | 1.375 | 1.392 | 1.385 / 1.385 / 1.393 | 1.447 | 1.778 |

- Every training beats the tuned rule at every volatility, and no interval over
  workload seeds includes zero. The trainings differ by at most 0.025, less than
  the smallest gain over the rule (0.034).
- Splitting lowers cost in every training by 0.069 to 0.074 at volatility 0.5,
  0.056 to 0.064 at 1, 0.028 to 0.032 at 2 and 0.002 to 0.010 at 4.
- The 0.7 margin was chosen with the first training and reused, not re-tuned.
- Simulator only.

## The wider cluster comparison: the adaptive agent beats every rule on all eight seeds (23 December 2026)

Run as planned above; `results/recorded/cluster-wide.csv` (112 episodes, the run
id in each row). No refused, suspect or divergent step in any of them.

```
vol 1.0 static control spread max 0.0
                  mean_latency_ms  gb_moved_total  lease_changes_total  mean_imbalance  cost_w030  n
policy                                                                                              
adaptive                  116.611         409.482              120.750           0.704      1.298  8
adaptive-nosplit          126.713         521.338               94.125           0.785      1.424  8
aware32                   133.668         555.146               90.250           0.814      1.501  8
follow                    129.901         599.707               86.375           0.799      1.469  8
static                    223.575           0.000                0.000           0.367      2.272  8
adaptive-adaptive-nosplit: -0.126 [-0.169,-0.079] lower on 7/8
adaptive-aware32: -0.203 [-0.263,-0.142] lower on 8/8
adaptive-follow: -0.171 [-0.236,-0.107] lower on 8/8
adaptive-static: -0.975 [-1.026,-0.903] lower on 8/8

vol 4.0 static control spread max 0.0301
          mean_latency_ms  gb_moved_total  lease_changes_total  mean_imbalance  cost_w030  n
policy                                                                                      
adaptive          149.122         162.012              172.125           0.834      1.599  8
aware             160.762           0.000              157.125           0.683      1.676  8
dqn1              195.117         156.240              121.375           0.856      2.060  8
dqn2              194.485         195.996              121.750           1.037      2.078  8
dqn3              204.632         258.545              166.250           0.890      2.174  8
dqn4              198.098         275.332               98.500           0.924      2.115  8
follow            174.507         891.709              110.000           0.924      1.971  8
static            223.860           0.000                0.000           0.429      2.282  8
adaptive-aware: -0.077 [-0.108,-0.048] lower on 8/8
adaptive-dqn1: -0.461 [-0.553,-0.369] lower on 8/8
adaptive-dqn2: -0.479 [-0.561,-0.400] lower on 8/8
adaptive-dqn3: -0.575 [-0.648,-0.515] lower on 8/8
adaptive-dqn4: -0.516 [-0.568,-0.466] lower on 8/8
adaptive-follow: -0.372 [-0.428,-0.319] lower on 8/8
adaptive-static: -0.683 [-0.753,-0.608] lower on 8/8
adaptive-dqn_mean: -0.508 [-0.579,-0.440] lower on 8/8
```

- Both questions are answered yes: the agent beats the tuned rule at both
  volatilities, and splitting pays at volatility 1 (seven of eight seeds).
- At volatility 1 the simulator-tuned `aware32` is worse than follow here, though
  it was better in the simulator, so follow is the rule to compare against.
- Leader fortification is off, chosen after the refusals at the default setting,
  where the earlier look-ahead agent and the rule could not be separated.
- Cluster latency is 8 to 22% above the simulator's, same policy and seeds.

## No further training round: the room it could use was not shown to be learnable (23 December 2026)

`scripts/improvement_room.py`, 768 states from seeds 1000 to 1015 at four
volatilities. Up to four of the agent's best-rated actions, its best copy, its
best split and doing nothing were each followed by 23 windows played by the
agent itself.

- With hindsight, the best listed action saves 0.18, 0.22, 0.50 and 0.56 more
  than the agent's choice over 24 windows (volatility 0.5, 1, 2, 4). This is an
  upper bound: it knows the future demand.
- To see how much of it could be learned, a linear correction to the agent's
  scores was fitted on twelve seeds and tested on the other four, in turn. Over five
  variants the gain was between -0.006 and 0.058, and every interval over seeds
  includes zero. It was positive at volatility 0.5 and negative at 2 and 4.
- By the rule set beforehand, no further round is trained. The check is small
  and linear, so it does not show that such a round could not help. It stays in
  the paper as future work.
- The reported agent is final: `results/recorded/lookahead-adaptive.npz`.

## Plan for the default-setting comparison, written before it was run (23 December 2026)

The wider comparison turned leader fortification off. This repeats it with every
CockroachDB lease setting at its default, on the same seeds (5000 to 5007, none
used for tuning) and with the same frozen policies: static, follow, the tuned
rule and the adaptive agent, at volatility 4 and 1. Each moving policy runs
twice: unchanged, and with the check that leaves a refused shard alone for eight
windows (`-wait`, chosen earlier on seeds 1000 and 1001). The check is applied to
every moving policy alike. Main comparison: with the check, agent against each
rule, paired over the eight seeds. Reported whatever the outcome, beside the
results with fortification off.

## A workload from real page views, and a warning from its tuning weeks (23 December 2026)

`scripts/build_wikipedia_workload.py` replays Wikimedia's daily views per page and
country (arXiv:2308.16298), spread over local hours by a measured daily rhythm.
One window is an hour. Real: which pages are read, from which country, how much on
each day, and the shape of the day. Not real: the same rhythm for every country,
the 76/24 split of the United States, and the writes and transactions, which follow
the synthetic workload's rules. At the scale of days demand hardly moves (the
busiest region changes for 1.4% of cells from one day to the next), so the test is
hourly.

First look, 16 tuning weeks (March to September 2024), cost at w = 0.30: tuned rule
with splits 1.223 (horizon 8; 1.233 at 16), the same rule without splits 1.346,
follow 1.421, **adaptive agent unchanged 1.431**, Lion-style 1.605, static 1.647.
The agent does not transfer to this workload as it stands. Splitting pays for the
rule here.

Plan. The 32 test weeks (October 2024 to December 2026) have not been looked at.
Tuning and any retraining use March to September 2024 only. The unchanged agent is
tested and reported whatever else is tried, next to any retrained one.

Retraining, planned before any of it was run: the agent's recipe is kept, and four
rounds of 8,000 labeled states each from 75 training episodes (2 March to 6 August
2024) are added to the 32,000 synthetic states of `rep2`. The rollout rule uses
horizon 12, best of eight on validation weeks (8 August to 26 September 2024). The
margin is chosen on those weeks together with synthetic seeds 1000 to 1015. One agent
serves both workloads. It is then tested once on the 32 test weeks, and on fresh
synthetic seeds to see what the added data cost there.

## The default-setting comparison (23 December 2026)

Planned above; `results/recorded/cluster-default.csv`, 32 jobs, seeds 5000 to 5007.
Mean cost, CockroachDB's own lease settings:

| | agent | rule | follow | static |
|---|---|---|---|---|
| Volatility 1, with the check | 1.321 | 1.492 | 1.471 | 2.301 |
| Volatility 1, unchanged | 1.299 | 1.489 | 1.475 | |
| Volatility 4, with the check | 1.674 | 1.752 | 2.001 | 2.281 |
| Volatility 4, unchanged | 1.829 | 1.798 | 1.999 | |

- Volatility 1: refusals are rare. The agent beats both rules with the check
  (-0.150 [-0.235, -0.050] against follow, 7 of 8 seeds) and without it.
- Volatility 4 with the check: below follow on 8 of 8 (-0.326 [-0.395, -0.243]) and
  below the rule on 7 of 8, but that interval includes zero (-0.078 [-0.185, 0.010]).
- Volatility 4 without the check: the agent has 63 of 200 actions refused on average
  and is level with the rule (+0.031 [-0.052, 0.114], lower on 4 of 8).
- The check lowers the agent's cost by 0.154 [0.031, 0.294] there.
- One episode (rule, unchanged, volatility 4, seed 5002) stopped while the harness
  placed the starting shards ("already has a VOTER_FULL"). It was rerun alone on 24
  December (run 51475697588) and is included above.

## The retrained agent's setting, fixed before its test (24 December 2026)

`results/recorded/lookahead-both.npz`: the networks of training rounds 3 and 4, margin 0,
`margin_per_shift` 0.35. Six settings were tried. The one chosen has the lowest sum of
the validation-week cost and the mean synthetic cost over the four volatilities (seeds
1000 to 1015), the two workloads weighted equally:

| margin, per shift | page views, 8 validation weeks | synthetic 0.5 / 1 / 2 / 4 |
|---|---|---|
| 0, 0 | 1.178 | 1.128 / 1.251 / 1.471 / 1.525 |
| 0.05, 0 | 1.200 | 1.132 / 1.233 / 1.462 / 1.482 |
| 0.1, 0 | 1.216 | 1.130 / 1.218 / 1.446 / 1.477 |
| **0, 0.35** | **1.215** | **1.133 / 1.214 / 1.407 / 1.402** |
| 0, 0.7 | 1.246 | 1.133 / 1.205 / 1.350 / 1.369 |
| 0, 1.0 | 1.286 | 1.156 / 1.209 / 1.327 / 1.361 |

On the same weeks the tuned splitting rule (horizon 8) costs 1.217 and the agent before
retraining 1.429. So retraining closes the gap to the rule and is not expected to open
a clear lead, and it costs something on synthetic workloads that change quickly.

The one test, 32 later weeks: static, follow, lion, `aware8s`, `aware8`, the agent
before retraining and the retrained agent, each agent also with splits blocked. The
main comparison is the retrained agent against `aware8s`. Then the two agents and the
tuned rules on synthetic seeds 8000 to 8031 at four volatilities. Nothing is changed
after this.

## The page-view test: the retrained agent beats the tuned rule, narrowly (24 December 2026)

`results/recorded/pageviews-test.csv`, simulator, 32 weeks (October 2024 to December
2026), run once with everything fixed above. Cost at w = 0.30:

| static | Lion-style | agent before retraining (splits blocked) | follow | rule, no splits | rule with splits | retrained agent (splits blocked) |
|---|---|---|---|---|---|---|
| 1.640 | 1.591 | 1.360 (1.335) | 1.317 | 1.264 | 1.192 | **1.176** (1.229) |

Differences, 95% paired bootstrap interval:
- Retrained agent minus the tuned splitting rule: -0.017 [-0.026, -0.008], lower on 24 of
  32 weeks. Real, but only 1.4%.
- Minus follow: -0.141 [-0.161, -0.123], 32 of 32. Minus the agent before retraining:
  -0.185 [-0.199, -0.171], 32 of 32.
- Allowing splits lowers the retrained agent's cost by 0.053 [0.038, 0.069] and the
  rule's by 0.072 [0.052, 0.092].
- The agent before retraining is worse than follow (+0.044 [0.026, 0.061]). An agent
  trained on the synthetic workload alone did not carry over to real traffic.

## Plan for page views on CockroachDB, written before it was run (24 December 2026)

Every fourth test week (`results/recorded/wikipedia-hours-test8.npz`, episodes 0 to 7),
default lease settings, refused actions held back for eight windows. Policies: static,
follow, `aware8s`, the retrained agent, the same with splits blocked, and the agent
before retraining. Main comparison: retrained agent against `aware8s`. With eight weeks
and a simulator gap of 0.017, a clear answer there is unlikely; it is reported either way.

## What the page-view training costs on synthetic workloads (24 December 2026)

`results/recorded/retrained-synthetic-test.csv`, simulator, seeds 8000 to 8031, run once.
The tuned rule at volatility 0.5 was first run at horizon 32 by mistake; the chosen
horizon is 16 (as in the tests of 23 December) and is what the table gives.

| Volatility | tuned rule | agent before retraining | retrained | retrained minus rule |
|---|---|---|---|---|
| 0.5 | 1.175 | 1.142 | 1.132 | -0.043 [-0.056, -0.031] |
| 1 | 1.290 | 1.199 | 1.209 | -0.081 [-0.097, -0.065] |
| 2 | 1.407 | 1.351 | 1.402 | -0.005 [-0.025, 0.015] |
| 4 | 1.419 | 1.371 | 1.422 | +0.003 [-0.014, 0.019] |

The retrained agent keeps its lead when demand drifts slowly and loses it at
volatilities 2 and 4, where it ties with the tuned rule and is 0.051 worse than the
agent before retraining. It is the one agent of the two that is never worse than a
rule tuned for the condition; the price is the lead on fast synthetic workloads.

## Score loop: how it works and what it chose, with the plan for its one test (24 December 2026)

`scripts/score_agent.py` scores an agent on latency, accuracy (the share of the best
action's true saving that it captures), fragmentation (what being allowed to split is
worth) and speed (time per decision). `scripts/hill_climb.py` changes one setting at a
time and keeps a change only if the score rises and cost does not, on seeds 20100 to
20115 and then again on 1000 to 1015. Cost must also not rise on recorded page views
(16 tuning episodes).

It stopped after 28 rounds, when every single change from the best was refused. Two were
kept (`results/recorded/hillclimb-rounds.csv`):
1. Half of the networks replaced by three that also see each action's saving on a demand
   forecast (`src/fragalloc/forecast.py`). Cost -0.0065 on the climb seeds, -0.0094 on the
   check seeds.
2. `margin_per_shift` 0.7 to 0.6. Cost -0.0007 on both, which is within noise.

Networks trained with the forecast alone were refused: their choices were more accurate
but their cost was higher.

**Plan, written before the test.** The winner, `results/recorded/lookahead-climbed.npz`,
against `lookahead-adaptive.npz` on seeds 7000 to 7031 at volatility 0.5, 1, 2 and 4, run
once. Main comparison: mean cost over all four, paired by seed. The four parts of the
score are reported beside it. Nothing is changed afterwards, whichever way it falls.
The check seeds took part in the choice, so their gain is expected to shrink.

## The climbed agent's test: a small, confirmed gain (24 December 2026)

`results/recorded/climbed-test.csv`, simulator, seeds 7000 to 7031, run once as planned.

| | Cost | Latency (ms) | Accuracy | Worth of splitting | Decision (ms) | Score |
|---|---|---|---|---|---|---|
| Adaptive agent | 1.275 | 115.1 | 17.4% | 3.6% | 8.8 | 100 |
| Climbed agent | 1.264 | 114.4 | 22.7% | 4.2% | 25.9 | 107.2 |

- **Cost:** -0.0105 [-0.0146, -0.0061], or 0.8%, lower on 26 of 32 seeds.
- **By volatility:** -0.004 [-0.012, 0.003] at 0.5, -0.014 [-0.020, -0.008] at 1,
  -0.014 [-0.023, -0.005] at 2, -0.010 [-0.019, -0.001] at 4. No clear gain at 0.5.
- **Latency:** -0.63 ms [-1.04, -0.19]. **Data moved:** -19 GB [-30, -9] per episode.
- **Speed is the price:** a decision takes three times as long, because each action is
  also played forward on the forecast. Pricing all moves at once had first cut the
  adaptive agent's decision from 84 to about 9 ms, so both are faster than before.

Limits: simulator only, synthetic workloads only, one training of the forecast networks.
It was not compared with the agent retrained on page views (`lookahead-both.npz`), and
on the page-view tuning episodes it is still well behind the tuned rule (1.39 against
1.22), so it does not replace that agent there.

## Page views on CockroachDB: the retrained agent beats the tuned rule (24 December 2026)

`results/recorded/cluster-pageviews.csv`, eight test periods, default lease settings,
refused actions held back for eight windows, as planned above.

| | retrained agent | splits blocked | rule `aware8s` | follow | agent before retraining | static |
|---|---|---|---|---|---|---|
| cost | 1.318 | 1.453 | 1.369 | 1.565 | 1.629 | 1.823 |

- Retrained agent minus the rule: -0.051 [-0.085, -0.015], lower on 7 of 8 (simulator,
  same eight periods: -0.033, 7 of 8). Minus follow: -0.247 [-0.312, -0.176], 8 of 8.
- Splits allowed minus blocked: -0.135 [-0.196, -0.069], 7 of 8.
- Agent before retraining minus the rule: +0.260 [0.224, 0.305], 0 of 8.
- Refusals average 2 per 200 actions for the retrained agent and the rule, 9 for the
  agent before retraining. Latency is 13 to 21% above the simulator.
- The follow episode on period 6 failed while the harness placed the starting shards
  (a lease did not settle) and was run again alone (run 51514297273); the rerun is in the table.

## Combining the climbed agent with the page-view agent: choice and plan (24 December 2026)

The page-view agent (`lookahead-both.npz`) only ties with the tuned rule on fast synthetic
workloads. Can it keep its page-view result and win back that lead? Eighteen settings were
tried with `scripts/combine_agents.py`, on the eight validation periods and synthetic seeds
1000 to 1015 (`results/recorded/combine-choices.csv`), and compared by the sum of the two
mean costs, the rule already used for `lookahead-both.npz`:

| networks | margin per shift | page views | synthetic 0.5 / 1 / 2 / 4 | sum |
|---|---|---|---|---|
| page-view agent alone | 0.35 | 1.215 | 1.133 / 1.214 / 1.407 / 1.402 | 2.503 |
| with the climbed agent | 0.35 | 1.303 | 1.103 / 1.179 / 1.357 / 1.363 | 2.554 |
| six new ones alone | 0.35 | 1.213 | 1.128 / 1.234 / 1.385 / 1.405 | 2.501 |
| **page-view agent with the six new ones** | **0.35** | **1.213** | **1.109 / 1.198 / 1.372 / 1.378** | **2.477** |

- Voting with the climbed agent trades one workload for the other: better on synthetic
  demand, worse on page views.
- So six networks with the forecast inputs were trained on both workloads (28,000
  synthetic states and 22,000 from the page-view training periods, March to August 2024).
  Voting with the page-view agent's networks they are level with it on page views and
  better at every volatility.

**Plan, written before the test.** `results/recorded/lookahead-combined.npz` (the bold row)
is run once with `scripts/test_combined.py`, against the page-view agent, the adaptive
agent, the tuned rule and follow traffic, on: 31 periods between the earlier test periods
(`wikipedia-hours-test2.npz`, October 2024 to December 2026, never run), and synthetic
seeds 9000 to 9031 at volatility 0.5, 1, 2 and 4.

It counts as better than the page-view agent only if both hold, by 95% paired intervals:
1. mean synthetic cost is lower, the whole interval below zero;
2. on page views the interval's upper end is below +0.01.

If both hold it goes to CockroachDB, eight of these periods, beside the page-view agent and
the rule. Nothing is changed after this. The validation gain (0.025 on synthetic) is
expected to shrink, because it was the best of eighteen.

## The combined agent's test: better than the page-view agent on both workloads (24 December 2026)

`results/recorded/combined-test.csv`, simulator, run once as planned. Mean cost:

| | combined | splits blocked | page-view agent | adaptive agent | tuned rule | follow |
|---|---|---|---|---|---|---|
| Page views, 31 new periods | **1.169** | 1.223 | 1.175 | 1.349 | 1.181 | 1.311 |
| Volatility 0.5 | **1.129** | 1.201 | 1.138 | 1.154 | 1.200 | 1.303 |
| Volatility 1 | **1.210** | 1.260 | 1.222 | 1.224 | 1.315 | 1.365 |
| Volatility 2 | 1.397 | 1.424 | 1.419 | **1.362** | 1.411 | 1.543 |
| Volatility 4 | 1.389 | 1.400 | 1.425 | **1.367** | 1.431 | 1.741 |

- **Against the page-view agent both conditions hold.** Synthetic: -0.020 [-0.026, -0.014],
  lower on 27 of 32 seeds and at every volatility. Page views: -0.006 [-0.012, -0.0005].
- **Against the tuned rule:** -0.013 [-0.020, -0.005] on page views, -0.071 [-0.087, -0.054]
  at volatility 0.5, -0.105 [-0.128, -0.081] at 1 and -0.042 [-0.063, -0.021] at 4. At 2 the
  interval includes zero (-0.013 [-0.034, 0.006]).
- **The lead on fast demand is only partly won back.** The adaptive agent, trained on
  synthetic demand alone, is still better at volatility 2 (by 0.036) and 4 (by 0.022).
- **Splitting pays on every workload:** 0.055 on page views and 0.072, 0.050, 0.027 and
  0.011 at volatility 0.5, 1, 2 and 4, every interval above zero.

The periods lie between weeks the page-view agent was tested on, so they are new data but
not a new workload.

**Plan for CockroachDB, written before it was run.** As the page-view runs of 24 December:
default lease settings, refused actions held back for eight windows. The combined agent, the
page-view agent and the rule on (a) every fourth new period
(`wikipedia-hours-test2-8.npz`, episodes 0 to 7, rule `aware8s`) and (b) synthetic
volatility 4, seeds 9000 to 9007 (rule `aware`), where the page-view agent was weakest. In the
simulator the gap to the page-view agent on these eight periods is 0.005, so (a) can show
that the agent carries over and beats the rule, not that it beats the page-view agent.
All results are reported.

## The combined agent on CockroachDB: level with the page-view agent, and both beat the rule 16 times out of 16 (24 December 2026)

`results/recorded/cluster-combined.csv`, 16 jobs run as planned, 200 windows each, no
suspect or divergent steps. The order of the three policies rotated from job to job.

| cost (latency, ms) | combined agent | page-view agent | tuned rule |
|---|---|---|---|
| Page views, 8 new periods | 1.341 (123.5) | 1.335 (122.9) | 1.384 (128.1) |
| Volatility 4, seeds 9000 to 9007 | 1.604 (147.5) | 1.623 (146.4) | 1.793 (172.5) |

- **Combined minus page-view agent:** +0.007 [-0.004, 0.021] on page views, lower on 3 of
  8; -0.018 [-0.059, 0.019] at volatility 4, lower on 5 of 8. The simulator's small gain
  is not confirmed: eight episodes cannot resolve it, and on page views the sign is reversed.
- **Combined minus the rule:** -0.042 [-0.060, -0.025] and -0.189 [-0.277, -0.121], lower
  on 8 of 8 each.
- **Page-view agent minus the rule:** -0.049 [-0.067, -0.030] and -0.170 [-0.261, -0.098],
  lower on 8 of 8 each. These are new periods and seeds for that agent, so they repeat its
  earlier CockroachDB result (-0.051 on page views). At volatility 4, where the simulator
  has it level with the rule, it is clearly ahead on the database.
- The rule has 17 of 200 actions refused on average at volatility 4, the agents 3 and 6.
  That may explain part of the wider gap there; it was not tested.

**Decision:** the page-view agent stays the main one. The combined agent has twice as many
networks and needs a forecast, for a gain seen only in the simulator.

## The page-view agent over both sets of test periods (24 December 2026)

From `pageviews-test.csv`, `combined-test.csv`, `cluster-pageviews.csv` and
`cluster-combined.csv`, page-view agent (`lookahead-both.npz`) minus the tuned rule:

| | first periods | new periods | all |
|---|---|---|---|
| Simulator | -0.017 [-0.026, -0.008], 32 | -0.006 [-0.014, 0.002], 31 | -0.012 [-0.018, -0.006], 63 |
| CockroachDB | -0.051 [-0.085, -0.015], 8 | -0.049 [-0.067, -0.030], 8 | -0.050 [-0.070, -0.030], 16 |

The simulator lead is smaller on the new periods and not certain there. The paper now
quotes the pooled 1.0% and 3.6% instead of the first test's 1.4% and 3.7%.

## Plan for the migration weight, written before it was run (24 December 2026)

Correction: the look-ahead agents are already conditioned on the weight. In every
collection round half the episodes draw it between 0.1 and 1.5 (log-uniform), and the
weight and each action's charge are inputs. What was tested so far is only volatility 4 at
0.1 and 1.0, against a rule tuned at 0.30. No agent is retrained for this test.

- Weights 0.1, 0.6 and 1.0, at volatility 0.5, 1, 2 and 4 and on page views. The results at
  0.30 are already in.
- The cost-aware rule is tuned for each weight and condition: horizons 0.25, 0.5, 1, 2, 4,
  8, 16, 32, 64, each with and without splits, on seeds 1000 to 1015 or the 16 page-view tuning
  episodes; lowest mean cost.
- Test, once: seeds 9100 to 9131; page views on `wikipedia-hours-test2.npz`, whose periods
  were run at 0.30 only. The agents are fixed, so nothing was chosen on them.
- Policies: both look-ahead agents (synthetic training; both workloads), each also told that
  the weight is 0.30 whatever it is charged, the tuned rule, follow traffic, static hash.
- Questions: does the agent beat the rule tuned for that weight, and does it cost less
  when told the true weight than when told 0.30?

## Plan for the repeat trainings, written before they were run (24 December 2026)

The page-view agent (`lookahead-both.npz`) has been trained once. It is trained twice more
from scratch, each with its own synthetic states and its own page-view states:

- Repeat 2: the synthetic states of synthetic run 3 (32,000), first played by the agent
  trained on them. Repeat 3: 32,000 new synthetic states (seeds 411 to 424) and the agent
  trained on them. Each then has four rounds of 8,000 page-view states (seeds 721 to 724 and
  731 to 734).
- Nothing is chosen again. Both take the published setting: the networks of rounds 3 and
  4, margin 0, margin per shift 0.35. The network initializations are the same three
  seeds in every training, so the repeats differ in their data.
- Simulator: page-view test sets 1 and 2, and synthetic seeds 9200 to 9231 at each
  volatility, against the tuned rule and the published agent.
- CockroachDB, default settings with the refusal check: the eight page-view periods of
  `wikipedia-hours-test8.npz` and seeds 9000 to 9007 at volatility 4. Every job runs both
  repeats, the published agent again and the tuned rule, so the comparison is within the
  job and the published agent's second run shows the run-to-run noise.
- All results are reported, whichever way they fall.

## Plan for the unstable network, written before it was run (24 December 2026)

The injected delays so far are constant. netem now also takes jitter and loss. Levels from
Gaia (Mraz et al., arXiv 2605.30156), who use jitter of 10% of the mean latency and report
that cloud providers keep loss below 0.1%, with 1 to 2% on poor links:

- Ordinary: jitter 10% of each one-way delay, normally distributed, loss 0.1% each way.
- Poor: the same jitter, loss 1% each way.
- Eight page-view periods of `wikipedia-hours-test2-8.npz`, default settings with the
  refusal check: the published agent, the tuned rule, follow traffic and static hash. The
  stable-network runs of the first two on the same periods exist. No policy is retrained
  or retuned.
- Main comparison: the agent against the rule at each level.

## Scope of the last round of work (24 December 2026)

Goal: close the gaps the MCNA paper states about itself, on free infrastructure, by 5
January, within six pages and with `lookahead-both.npz` as the paper's agent. In scope:
the migration weight, repeat trainings on CockroachDB, jitter and packet loss, the price of
a lease move, the transaction mix. Each item goes round the same loop: write the
question and the test down, get the baseline, choose on tuning data only, confirm, test
once, log it whichever way it falls, then check it against this list before the next.
Out of scope: new agent designs, rented regions, a change of the main agent for a small gain.

## What a lease move costs on CockroachDB (24 December 2026)

`scripts/lease_move_cost.py`, on 45 recorded cluster episodes (15 of the 16 runs behind
`cluster-combined.csv`; the artifact of the other could not be downloaded). Each was replayed
in the simulator with the same actions (correlation of measured and simulated window
latency 0.920). Unexplained latency of windows that start with a lease move, minus that of
windows without any action, by episode:

- Synthetic: +0.6 ms [-2.8, 3.9]. Page views: +4.4 ms [2.4, 6.3].
- A replica copy adds -0.1 [-4.4, 3.6] and +3.5 [0.6, 6.6]; a refused action on page views
  +12.3 [5.2, 20.3], on 119 windows.

This is already inside every latency measured on the database. The simulator leaves it
out. Charging 6.3 ms, the upper end, for each move changes the agent's lead over the tuned
rule from -0.0167 to -0.0143 on page views (first test), and from -0.0435, -0.0810 and
-0.0046 to -0.0382, -0.0730 and -0.0027 at volatility 0.5, 1 and 2. At volatility 4 the
page-view agent makes fewer moves than the rule. Break-even on page views: 43 ms per extra
move in the simulator, 96 and 177 ms in the two CockroachDB sets.

Limits: windows are compared within an episode, not at random, and a window's
latency is its mean, so a pause of a few requests shows only in proportion.

## Plan for the transaction mix, written before it was run (24 December 2026)

No public trace was found that has transactions, writes and client regions together; Gaia
(arXiv 2605.30156) likewise says production mixes still need study. The page-view episodes
therefore keep a modeled mix (20% transactions of three cells, 80% reads), and the test is
whether the result depends on it. Mixes, as reads / transactions: 0.99 / 0.05 (close to
Wikipedia itself), 0.5 / 0.2 (update heavy), 0.8 / 0.5 and 0.5 / 0.5 (transaction heavy).

- The rule is tuned again for each mix on the 16 tuning episodes, over horizons 1, 2, 4,
  8, 16 and 32 with and without splits. The agents are not told and not retrained.
- Test on `wikipedia-hours-test2.npz`: published agent, tuned rule, follow, static.

## Plan for the last hill climb, written before it was run (24 December 2026)

The score loop (`scripts/hill_climb.py`) started from the synthetic agent. It is run
once more, from the paper's agent, with the two repeat trainings as other weights it may
take. It chooses on seeds 20100 to 20115, confirms on 1000 to 1015, and refuses any change
that raises cost, loses more than one point of accuracy, or raises cost on the page-view
tuning episodes. It ends when every single step is refused.

A winner is tested once on seeds 9300 to 9331. All recorded page-view periods have been
used, so there it can only be checked on used ones, and the log must say so. The paper's agent
stays unless the gain is at least 1% on both workloads (Tino's decision of 24 December
to keep it, and the scope above).

## The rule's settings for the weight test, chosen on tuning runs (25 December 2026)

Lowest mean cost over 16 tuning episodes (`s`: may split):

| Weight | 0.5 | 1 | 2 | 4 | page views |
|---|---|---|---|---|---|
| 0.1 | aware64s | aware32 | aware0.5 | aware0.25 | aware4s |
| 0.6 | aware64s | aware4s | aware2 | aware0.25 | aware16s |
| 1.0 | aware64s | aware4s | aware2 | aware0.25 | aware32s |

At volatility 0.5 the longest horizon tried won, by 0.003 or less over 32 windows.

## The unstable network: the order and the lead hold (25 December 2026)

`results/recorded/cluster-unstable.csv`, eight page-view periods of
`wikipedia-hours-test2-8.npz` at each level, default settings, jitter 10% of each delay:

| | agent | tuned rule | follow | static | agent minus rule | agent minus follow |
|---|---|---|---|---|---|---|
| no jitter, no loss (earlier) | 1.335 | 1.384 | | | -0.049 [-0.067, -0.030], 8 of 8 | |
| loss 0.1% | 1.372 | 1.430 | 1.554 | 1.909 | -0.058 [-0.071, -0.044], 8 of 8 | -0.182 [-0.226, -0.138], 8 of 8 |
| loss 1% | 1.475 | 1.536 | 1.667 | 2.061 | -0.061 [-0.085, -0.040], 8 of 8 | -0.192 [-0.236, -0.148], 8 of 8 |

Relative to the rule the lead is 3.6%, 4.0% and 3.9%. An unstable network makes every
policy slower and leaves the order as it was. Refused actions stayed at one per episode or
fewer on average.

Four of the 16 jobs lost one or more episodes at setup, before anything was measured
(a placement that did not take, or stores numbered against the harness's assumption). Only
the missing episodes were run again, one of them twice for the same reason, so in three
periods the policies did not share a runner.

## The movement-weight test: a lead at low weights, a tie on page views at high ones (25 December 2026)

`results/recorded/weight-test.csv`, simulator, seeds 9100 to 9131 and the 31 periods of
`wikipedia-hours-test2.npz`, run once. Cost of the page-view agent and the synthetic agent
minus the rule tuned for that weight and condition:

| Weight | Condition | page-view agent - rule | synthetic agent - rule | page-view agent told the weight - told 0.30 |
|---|---|---|---|---|
| 0.1 | 0.5 | -0.037 [-0.050, -0.024] | -0.038 [-0.050, -0.024] | -0.009 [-0.014, -0.003] |
| 0.1 | 1 | -0.082 [-0.105, -0.061] | -0.090 [-0.113, -0.070] | -0.001 [-0.008, 0.006] |
| 0.1 | 2 | -0.090 [-0.107, -0.075] | -0.115 [-0.130, -0.099] | -0.036 [-0.049, -0.024] |
| 0.1 | 4 | -0.060 [-0.073, -0.047] | -0.072 [-0.086, -0.057] | -0.021 [-0.034, -0.009] |
| 0.1 | page views | -0.029 [-0.037, -0.022] | 0.152 [0.129, 0.174] | -0.019 [-0.025, -0.013] |
| 0.6 | 0.5 | -0.042 [-0.056, -0.028] | -0.046 [-0.059, -0.034] | 0.003 [-0.002, 0.008] |
| 0.6 | 1 | -0.083 [-0.103, -0.064] | -0.104 [-0.120, -0.088] | 0.004 [-0.005, 0.013] |
| 0.6 | 2 | **0.061 [0.039, 0.082]** | -0.012 [-0.031, 0.008] | -0.035 [-0.050, -0.019] |
| 0.6 | 4 | -0.003 [-0.022, 0.018] | -0.045 [-0.059, -0.031] | -0.062 [-0.079, -0.045] |
| 0.6 | page views | 0.002 [-0.004, 0.009] | 0.174 [0.156, 0.193] | 0.011 [0.004, 0.016] |
| 1.0 | 0.5 | -0.050 [-0.064, -0.035] | -0.054 [-0.066, -0.041] | 0.001 [-0.008, 0.010] |
| 1.0 | 1 | -0.028 [-0.047, -0.009] | -0.052 [-0.068, -0.036] | -0.017 [-0.028, -0.003] |
| 1.0 | 2 | **0.067 [0.040, 0.094]** | 0.013 [-0.010, 0.035] | -0.167 [-0.195, -0.141] |
| 1.0 | 4 | -0.032 [-0.049, -0.016] | -0.041 [-0.052, -0.031] | -0.172 [-0.204, -0.141] |
| 1.0 | page views | 0.004 [-0.006, 0.014] | 0.176 [0.159, 0.193] | 0.017 [0.009, 0.024] |

- The page-view agent beats the rule in all five conditions at weight 0.1. At 0.6 and 1.0
  it is level with it on page views and clearly worse at volatility 2.
- The synthetic agent is never worse than the rule on synthetic demand, and level at volatility
  2 for the two higher weights.
- The agents use the weight: told the true one they cost up to 0.172 less, mostly when
  demand drifts fast and moves are dear. On page views at the higher weights the
  page-view agent does slightly worse told the truth than told 0.30.
- The rule is retuned for every cell of this table; the agent is one set of networks.

## The two repeat trainings in the simulator: the page-view result repeats (25 December 2026)

`results/recorded/repeat-trainings.csv`: seeds 9200 to 9231 at each volatility, and both page-view
test sets (used before, by the paper's agent). Mean cost, and each training minus the tuned rule:

| Workload | rule | paper's agent | repeat 2 | repeat 3 | paper's - rule | repeat 2 - rule | repeat 3 - rule |
|---|---|---|---|---|---|---|---|
| page views, first 32 | | 1.176 | 1.174 | 1.177 | | | |
| page views, other 31 | | 1.175 | 1.171 | 1.172 | | | |
| volatility 0.5 | 1.192 | 1.145 | 1.150 | 1.151 | -0.046 [-0.062, -0.031] | -0.042 [-0.057, -0.027] | -0.041 [-0.055, -0.029] |
| volatility 1 | 1.324 | 1.222 | 1.221 | 1.230 | -0.102 [-0.123, -0.081] | -0.103 [-0.121, -0.084] | -0.094 [-0.112, -0.076] |
| volatility 2 | 1.433 | 1.423 | 1.390 | 1.409 | -0.010 [-0.031, 0.012] | -0.043 [-0.059, -0.027] | -0.023 [-0.039, -0.006] |
| volatility 4 | 1.470 | 1.450 | 1.428 | 1.473 | -0.020 [-0.043, 0.001] | -0.042 [-0.062, -0.023] | 0.003 [-0.018, 0.023] |

On page views the three trainings differ by at most 0.004. On synthetic demand all three beat
the rule at volatility 0.5 and 1. At 2 and 4 the result depends on the training: ahead or level.

## Plan for the last training round, written before it was run (25 December 2026)

Tino asked for one more round of training, evaluation and hill climbing. The target is the weak
spot of the weight test: the page-view agent loses to the tuned rule at volatility 2 when
moving data is dear, and only ties it on page views. A likely reason is that its synthetic
training states were never collected with the page-view agent itself driving.

- Two trainings, each starting from the paper's agent and its data. In each of four rounds the
  current agent drives 8,000 new synthetic states and 4,000 new page-view states (March to
  July 2024), and three networks are fitted to all data so far. Half of the synthetic episodes
  are drawn at volatility 1.4 to 3 and weight 0.3 to 1.5 (`--hard`).
- They differ in one thing: training B plays out its look-ahead with the horizons that won
  the later tuning runs (`--tuned-teacher`), training A with the ones used so far.
- After each round: cost on tuning seeds 1000 to 1015 and the page-view tuning episodes, at weights
  0.3 and 1.0. This is for reading progress and choosing candidates, not for claims.
- The hill climb starts from the paper's agent. It may take any of: the two repeat trainings,
  the last two rounds of A and B, and those voting with the paper's agent. A step must raise the
  score, and must not raise cost on the climb and check workloads, on the page-view tuning episodes, or on
  either at weight 1.0 (`--dear-weight 1.0`), nor lose more than one point of accuracy.
- The winner is tested once: seeds 9300 to 9331 at each volatility, and 12 page-view periods
  from September 2023 to February 2024 (`wikipedia-hours-2023.npz`), which no run has used.
  They come before the training weeks, not after. There are only 12 because the source has
  no United States data before 19 September 2023 and gaps in October and November. Weights
  0.3 (the paper's) and 1.0.
- Unchanged rule: the paper's agent is replaced only if the winner costs at least 1% less on
  both workloads at weight 0.3. This replaces the plan for the last hill climb above.

## The repeat trainings on CockroachDB (25 December)

Eight page-view periods and synthetic seeds 9000 to 9007 at volatility 4, default lease settings. One episode of the paper's agent (page views, period 2) was rerun because its cluster did not start correctly.

| Agent | Page views, cost minus the tuned rule | Volatility 4, cost minus the tuned rule |
|---|---|---|
| Paper's agent | -0.035 [-0.055, -0.014], 7 of 8 | -0.139 [-0.225, -0.058], 7 of 8 |
| Repeat 2 | -0.038 [-0.061, -0.014], 7 of 8 | -0.133 [-0.206, -0.068], 8 of 8 |
| Repeat 3 | -0.041 [-0.055, -0.023], 7 of 8 | -0.124 [-0.198, -0.054], 7 of 8 |

All three trainings beat the rule on both workloads, and no repeat differs clearly from the paper's agent. The result does not depend on one lucky training.

## The transaction mix: the lead over the rule does not carry over (25 December)

`results/recorded/transaction-mix.csv`, 31 page-view periods in the simulator, run once. The rule was tuned again for each mix; the agent was trained at 80% reads and 20% transactions and was not changed.

| Reads / transactions | agent | tuned rule | follow | static | agent minus rule | agent minus follow |
|---|---|---|---|---|---|---|
| 0.99 / 0.05 | 0.754 | 0.725 (16 windows, splits) | 0.875 | 1.020 | +0.029 [+0.022, +0.035], 2 of 31 | -0.121 [-0.134, -0.110], 31 of 31 |
| 0.5 / 0.2 | 1.394 | 1.380 (8, splits) | 1.593 | 2.001 | +0.015 [+0.008, +0.022], 9 of 31 | -0.199 [-0.222, -0.176], 31 of 31 |
| 0.8 / 0.5 | 1.790 | 1.805 (4, splits) | 1.949 | 2.492 | -0.015 [-0.042, +0.009], 18 of 31 | -0.158 [-0.193, -0.126], 30 of 31 |
| 0.5 / 0.5 | 2.105 | 2.091 (4, splits) | 2.361 | 3.032 | +0.014 [-0.014, +0.044], 11 of 31 | -0.256 [-0.290, -0.224], 31 of 31 |

The agent beats following traffic in every mix. It loses to the tuned rule in two mixes and is level in two. The rule scores moves with a cost model that knows the mix; the agent only sees the mix in the demand it is given and never saw another one in training. This matches the earlier finding that it must be trained on demand like that it will serve. It is a limit on the claim and goes in the paper as such.

## The last training round: tested once, and the paper's agent stays (25 December)

Two trainings of four rounds (81 with the tuned teacher, 82 with the earlier one). The hill climb tried 17 changes and kept one: networks of training 82 voting with the paper's agent (climb cost -0.0043, check -0.0127). Winner: `results/recorded/lookahead-both-last.npz`. Test, `results/recorded/last-round-test.csv`:

| Winner minus the paper's agent | weight 0.3 | weight 1.0 |
|---|---|---|
| Synthetic, seeds 9300 to 9331, mean of four volatilities | -0.0041 [-0.0104, 0.0023], 0.3% | -0.0178 [-0.0281, -0.0079], 1.3% |
| of which volatility 2 | -0.021 [-0.033, -0.009] | -0.039 [-0.059, -0.018] |
| Page views, 12 periods of late 2023 | -0.002 [-0.006, 0.004], 0.2% | -0.006 [-0.009, -0.003] |

The rule asked for 1% on both workloads at weight 0.3, so the paper's agent stays and no CockroachDB runs follow. The round did repair part of the weak spot: at volatility 2 and weight 1.0 the winner is level with the tuned rule (+0.010 [-0.013, 0.033]) where the paper's agent loses (+0.049 [0.019, 0.078]).

On the 12 new page-view periods the paper's agent is level with the tuned rule (-0.000 [-0.008, 0.008], 6 of 12). Pooled over all 75 test periods the lead is 0.0098 [0.0045, 0.0151], 0.8%, 50 of 75. The paper now quotes this instead of 1.0% over 63.

At weight 1.0 and volatility 1 the paper's agent led the rule by only -0.012 [-0.032, 0.008] on these seeds, against -0.028 (interval below zero) in the weight test.

## Plan: where the rule's lead over follow traffic comes from, written before it was run (25 December)

A review found that the paper's sentence "most of the gain comes from pricing movement" was not shown, because the tuned rule also knows the full cost model and may split. The simulator separates the steps: follow traffic; the same signal with movement priced (`priced<h>`, `PricedFollowPolicy`); the cost-aware rule without splits; with splits. Each step's horizon is tuned on the 16 tuning episodes over 0.25 to 64 windows at each volatility and on page views, weight 0.3. They then run on the workloads of Tables I and III (seeds 5000 to 5031 and `wikipedia-hours-test.npz`). These have been used before; no choice about the agent depends on this, and the result is reported whichever way it falls.

**Result.** Simulator, 32 workloads each. Differences from follow traffic (`results/recorded/pricing-steps.csv`; tuned horizons in brackets):

| | follow | priced only | tuned rule of the paper | lead of the rule | from pricing |
|---|---|---|---|---|---|
| volatility 0.5 | 1.296 | 1.308 (64) | 1.183 | 0.113 | -0.012 |
| volatility 1 | 1.357 | 1.367 (64) | 1.317 | 0.040 | -0.010 |
| volatility 2 | 1.542 | 1.459 (0.25) | 1.416 | 0.126 | 0.084 |
| volatility 4 | 1.761 | 1.464 (0.25) | 1.443 | 0.318 | 0.297 |
| page views | 1.317 | 1.281 (8) | 1.192 | 0.125 | 0.036 |

Pricing movement explains most of the rule's gain only when demand moves fast. The old sentence was wrong and is replaced: a tuned rule with the same cost model obtains most of the agent's gain over follow traffic in every condition but volatility 1 (0.113 of 0.154, 0.040 of 0.155, 0.126 of 0.192, 0.318 of 0.366, 0.125 of 0.141).
The wider grid also found a better rule at volatility 0.5: 64 windows with splits, 1.175 instead of 1.183. The synthetic agent's lead there is then 0.033 [0.019, 0.047], not 0.040.

## Fixes after the adversarial review (25 December)

- Intervals from 8, 12, 16 or 43 workloads: Student t for up to 30, `scripts/paper_intervals.py`. The percentile bootstrap was too narrow with eight.
- The 16 page-view periods run on CockroachDB favor the agent in the simulator too (2.0%, against 0.8% over all 75), so 3.6% and 0.8% are not like for like.
- A rule that sets its own horizon and the agent with its network zeroed: run by the reviewing session, `results/recorded/self-setting-rule-test.csv`, scripts in the project folder `strengthening/review-baseline/`.
- Gigabytes on the cluster are calculated from replicas moved, scaled to 60 GB; the table holds 4,096 rows of 64 bytes.
- MorphoSys (PVLDB 2020) and RLShard (AIDB 2023) read in full: both decide fragmentation and allocation, neither has a distance term.
- Fig. 2 and the unstable-network table left the paper to make room; the numbers are in the text and in Fig. 2 (was 3).

**Refused moves and the retrained agent at volatility 4 (CockroachDB, seeds 9000 to 9007, fortification off).** Agent 1.583, rule 1.643: -0.060 [-0.100, -0.020], 7 of 8, nothing refused. With default settings the gap on the same workloads was -0.170. The paired reduction is 0.110 [-0.001, 0.221], so refusals may explain part of the gap but this is not certain. The agent stays ahead without them. File `cluster-retrained-fortification-off.csv`.

## Plan for the council's findings (26 December 2026, written before the runs)

A review of the eight-page draft reran parts of the simulator work and found that some
claims depend on things the paper does not say. Its numbers are not project results. This
plan redoes them here. The page-view periods and the review's answers are already known,
so these are corrections with fresh transactions, not blind tests. No agent is retrained.

**What the code confirms.** `TraceGenerator` draws the transactions from the episode
number, so episode n of the training, tuning and test files gets nearly the same ones.
The cluster replayed the 16 periods as episodes 0 to 7 of two smaller files and the simulator
as episodes 0, 4, ..., 28 of the full ones, so the two ran different transactions. New option
`txn_seed`: the transactions come from that seed and the episode. 0 keeps the old behavior.

1. **Page views, a rule that uses the previous day** (`daily<h>sx<k>`): the cost-aware rule,
   scoring moves on the next k hours as they were 24 hours earlier, averaged; the last window
   until a day of history exists. It is told the period is one day. Tuning: 16 tuning periods,
   transaction seeds 1 and 2; horizon 4, 8, 16, 32, 64 with splits and 8, 16 without; k in
   1, 2, 4, 8, 12, 24. The last-window rule is tuned on the same grid and draws. Lowest mean
   cost wins. Test: all 75 periods, eight draws each (seeds 101-108 for hours-test, 111-118 for
   hours-test2, 121-128 for hours-2023), `lookahead-both` against both rules and follow
   traffic. Unit of analysis: the period, averaged over its draws. t intervals.
2. **Same transactions as the cluster**: the two cluster files with `txn_seed` 0.
3. **Fixed shards**: 8, 10, 12 and 16 equal shards at the start with splits blocked, against
   6 with splits. Agents and the rule (its horizon retuned for each number). The number is also
   chosen on tuning data, so that "a well-chosen number" has a meaning. Tuning seeds
   1000-1015 and the tuning periods; test on seeds 9400-9431 (new) and the 75 periods with
   transaction draws 101, 111 and 121.
4. **Shuffled angles** (`shuffle_angles`): the same angles in random order over the cells,
   volatilities 0.5, 1, 2, 4, seeds 9400-9431, agent and rule with and without splits, rule
   horizon retuned on 1000-1015 with shuffled angles. The agent is not retrained.
5. **Other daily rhythms** (the views are recorded, their hours are not): the hours-test periods
   rebuilt with (a) a flat day, (b) each country given one of the five editions' own curves at
   random, (c) irregular days: each country's curve shifted by up to 3 hours, drawn anew for each
   day, and multiplied by log-normal noise (sigma 0.3) each hour. Settings of both rules
   stay as chosen in 1. Transaction draws 131 and 132.
6. **CockroachDB**: `both-wait`, `aware8s-wait` and `daily-wait` in one job per period, the 16 periods,
   `txn_seed` 201 (hours-test8) and 211 (hours-test2-8), default lease settings, order of the
   three rotated between jobs. The simulator runs the same 16 episodes. If tuning in 1 chooses
   another setting for either rule, the cluster uses that one.

**What the paper will say.** New rule below the agent: the abstract says so. Interval across
zero: "does as well as". Agent below: the claim stands. The same on CockroachDB; if the new rule
wins or ties there, the 3.6% leaves the abstract. Failed jobs are rerun, never dropped.

**Tuning (step 1), chosen before any test run.** Mean cost over the 16 tuning periods and two
draws: `daily16sx4` 1.2053 is the best of 42 settings of the new rule (next 1.2079), `aware8s` 1.2387 the
best of 7 of the last-window rule, as in the paper. The cluster's `daily` policy is `daily16sx4`.

**Addition to the plan (after step 1's result, before these runs).** The other page-view results in the
paper used the old transactions too, so they are rerun with fresh ones: the remaining policies of
the page-view table and the two repeat trainings on all 75 periods with the same eight draws; the
three other prices and the four other mixes on all 75 periods with draws 101/111/121 and 102/112/122,
with the rule settings already chosen for each price and mix. The paper reports these instead.

**Step 6, CockroachDB, done.** 16 jobs, 48 episodes, none failed (`results/recorded/cluster-daily.csv`).
Mean cost: `both` 1.314, `daily` 1.316, `aware8s` 1.349. Agent minus last-window rule -0.035
[-0.056, -0.014], 13 of 16; new rule minus agent +0.002 [-0.018, 0.023], agent lower on 11 of 16;
new rule minus last-window rule -0.033 [-0.045, -0.021], 15 of 16. In the simulator the same episodes
give -0.008 [-0.027, 0.010], -0.019 [-0.036, -0.001] and -0.027 [-0.036, -0.019]. As decided beforehand, a tie means
that the database lead leaves the abstract unless the tie is stated with it.

**Step 4, shuffled angles, done** (`controls-shuffled.csv`). Agent `lookahead-adaptive`, 32 workloads.

| Volatility | Agent | Splits blocked | Rule (tuned) | Agent minus blocked | Agent minus rule |
|---|---|---|---|---|---|
| 0.5 | 1.483 | 1.448 | 1.451 (`aware128s`) | +0.035 [0.020, 0.050] | +0.032 [0.011, 0.054] |
| 1 | 1.521 | 1.490 | 1.524 (`aware16`) | +0.031 [0.020, 0.042] | -0.004 [-0.022, 0.015] |
| 2 | 1.576 | 1.562 | 1.565 (`aware1`) | +0.014 [-0.004, 0.031] | +0.012 [-0.007, 0.030] |
| 4 | 1.555 | 1.549 | 1.551 (`aware0.25`) | +0.006 [-0.001, 0.013] | +0.004 [-0.016, 0.024] |

So both the gain from splitting and the agent's lead over the rule need neighboring cells with
similar users. The agent was not retrained on shuffled cells. With splits blocked it is level with the
rule at 0.5, 2 and 4 and 0.035 [0.019, 0.050] ahead at 1. The paper has to say this.

**Step 3, fixed shards, done** (`controls-shards.csv`). Agent, cost with splits against N fixed shards:

| Workload | Splits | 6 | 8 | 10 | 12 | 16 | N chosen on tuning | Splits minus chosen N |
|---|---|---|---|---|---|---|---|---|
| 0.5 | 1.152 | 1.217 | 1.178 | 1.151 | 1.156 | 1.171 | 16 | -0.019 [-0.032, -0.006] |
| 1 | 1.211 | 1.270 | 1.236 | 1.218 | 1.230 | 1.283 | 8 | -0.025 [-0.047, -0.004] |
| 2 | 1.355 | 1.385 | 1.360 | 1.355 | 1.370 | 1.437 | 8 | -0.005 [-0.030, 0.020] |
| 4 | 1.384 | 1.389 | 1.404 | 1.426 | 1.480 | 1.584 | 8 | -0.020 [-0.046, 0.006] |
| page views (75, one draw) | 1.188 | 1.245 | 1.266 | 1.204 | 1.214 | 1.269 | 10 | -0.016 [-0.024, -0.009] |

Ten fixed shards are level with splitting at 0.5, 1 and 2 and cost more at 4 (0.043) and on page views (0.016).
So most of the gain over six shards comes from having more of them, and splitting mainly saves choosing the number.
The rule also gains from eight fixed shards: 1.308, 1.412 and 1.461 at volatilities 1, 2 and 4. The agent still leads it, by
0.097 [0.072, 0.123], 0.057 [0.029, 0.085] and 0.078 [0.049, 0.106]. At 0.5 and on page views the rule does best with
six shards and splits; the agent leads by 0.022 [0.011, 0.034] and 0.007 [0.000, 0.013].

**Step 5, other rhythms, done** (`rhythms.csv`, 32 periods, two draws). Agent minus last-window rule: flat day +0.003
[-0.005, 0.012], each country its own curve -0.006 [-0.012, 0.001], irregular days +0.010 [0.005, 0.016]. New rule minus
agent: -0.023 [-0.031, -0.014], -0.023 [-0.030, -0.016], -0.027 [-0.034, -0.020]. The agent's small lead therefore depends
on the shared rhythm; the new rule's does not, even on irregular days.

**The other page-view results with fresh transactions, done** (`pageviews-fresh.csv`, 75 periods and eight draws;
`weight-fresh.csv` and `transaction-mix-fresh.csv`, 75 periods and two draws). Mean costs: previous-day rule 1.166, retrained agent
1.190, its repeat trainings 1.190 and 1.190, last-window rule 1.194, agent with splits blocked 1.244, rule without splits 1.278,
follow 1.335, agent before retraining 1.373 (1.347 with splits blocked), Lion-style 1.608, static 1.643.

- Both repeat trainings: 0.004 [0.001, 0.006] and 0.003 [0.001, 0.006] below the last-window rule, 0.024 and 0.025 above the new one.
- Agent before retraining minus follow: +0.038 [0.031, 0.045].
- Price, agent minus rule: -0.019 [-0.023, -0.014] at 0.1, +0.009 [0.005, 0.014] at 0.6, +0.007 [0.001, 0.012] at 1.0. The last two were
  level with the earlier transactions. Told the true price instead of 0.30 the agent costs 0.019 less, 0.015 more and 0.019 more.
- Mix (reads / transactions), agent minus rule: 99/5 +0.030 [0.027, 0.034], 50/20 +0.014 [0.009, 0.019],
  80/50 -0.003 [-0.012, 0.007], 50/50 +0.031 [0.021, 0.042]. Below follow in all four, by 0.127 to 0.274.
- Lease moves: 167 per episode for the agent, 158 for the last-window rule, 152 for the new rule. Charging each with the measured
  4.4 ms (not planned beforehand) leaves the agent level with the last-window rule (-0.0015 [-0.0042, 0.0012]) and the new
  rule 0.027 [0.025, 0.030] below the agent.

The paper's two versions now report these numbers. `scripts/paper_intervals.py` prints the intervals.
