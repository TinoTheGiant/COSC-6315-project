# Product principles

**Date:** 23 December 2026
**Read this before:** adding a feature, an experiment or a claim to the paper.

The product here is a research system and the evidence it produces. This page
says what it is for, who it serves, and the principles that settle an argument
about what to build next. [DESIGN.md](DESIGN.md) covers how it is built, and
[SECURITY.md](SECURITY.md) covers what can go wrong.

## What it is for

A distributed database usually decides how data is cut into shards, and where
each shard lives, without looking at where requests come from. When traffic
moves between regions, that layout becomes a poor fit and transactions slow
down. This project asks whether a learned agent can keep re-cutting and
re-placing the shards so that the layout follows the traffic, at a cost in
moved data that is worth paying.

The question began with a Deep Q-Network (DQN). The recorded answer is more
specific: the DQN agents lost to a simple rule that knows the price of a move,
and an agent trained from simulated look-ahead beat that rule. The numbers, and
the conditions attached to them, are in [results-log.md](results-log.md).

## Who it serves

| Reader | What they need |
|---|---|
| A reviewer or examiner | To see which run a number came from, and what it does not show |
| A database researcher | A fair comparison against strong rules, on a real database |
| Someone continuing the work | To repeat a run without the original laptop, a GPU or a budget |

## Principles

### 1. Compare against the strongest simple rule

An agent that beats only a weak baseline has shown very little. The cost-aware
rule was added because the paper admitted that no such rule had been tested,
and it then beat all four published DQN agents. A new agent is therefore
compared with that rule, tuned for the setting, as well as with static hashing
and follow traffic.

*This rules out:* reporting a gain over static hashing alone.

### 2. Moving data has a price

Low latency bought by constant movement is not a success. Policies are judged
on the whole objective: latency, data moved and load imbalance. Two policies
are compared only at the same migration weight, because a different weight is a
different question.

*This rules out:* a headline latency figure with no data-moved figure beside it.

### 3. The simulator teaches, the database decides

The simulator is fast enough to train in, but its latency comes from a formula.
A claim about a real database needs a run on CockroachDB. A result that exists
only in the simulator is labeled as simulator only.

*This rules out:* presenting a simulated number as a measurement.

### 4. Every number can be traced

A number in the paper must lead back to its configuration, seeds and code
version. For simulator results, `scripts/run_experiment.py` is the script whose
output may be cited, because it writes that record beside every table. Cluster
results carry the GitHub Actions run they came from.

*This rules out:* figures copied from a terminal or worked out by hand.

### 5. Decide the test before running it, then report it either way

Choices are made on tuning seeds. The final test uses seeds that nothing has
touched, runs once, and has its plan written in the results log beforehand.
Losses, refusals and withdrawn readings stay in the record.

*This rules out:* choosing a setting on test seeds, or dropping a poor run.

### 6. Fragmentation and allocation both stay in scope

Cutting shards and placing them are one problem in this project, so the agent
controls both. The value of each is measured separately by blocking splits and
running the same test again.

*This rules out:* claiming that splitting helps without the run that removes it.

### 7. It must run without a laptop, a GPU or a budget

Long work runs on GitHub Actions from a button. The cluster is built for each
job and removed afterwards. Losing a machine should cost one job, not the
project.

*This rules out:* a step that only works on one person's computer.

### 8. Any computer scientist should be able to follow it

Terms are explained where they first appear, and each result is stated in
plain words beside its number. A reader should not need a background in
distributed systems to understand what was found.

## What it is not

- **Not a production database administrator.** Nothing here should be pointed
  at a cluster that holds data anyone needs. SECURITY.md gives the reasons.
- **Not a throughput study.** The cost model has no queueing, and the cluster
  is driven at a fixed concurrency.
- **Not a durability or availability study.** The replication factor is fixed,
  and CockroachDB's own rebalancing is off for every policy except the `crdb`
  baseline.

## Using this page

When two options conflict, the principle listed first is a sensible default,
not a law. If a decision goes against a principle, record the reason in an
[architecture decision record](adr/). If the same exception keeps appearing,
change the principle here.
