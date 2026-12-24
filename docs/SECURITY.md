# Security principles and threat model

**Date:** 23 December 2026
**Read this before:** starting the cluster on a shared network, loading a model
from elsewhere, or editing a workflow.

This page covers two kinds of harm. The first is ordinary security: someone
gaining access they should not have. The second matters just as much for
research: a result that is wrong and looks right. The status of each threat was
checked against the code on the date above. S1 and S8
were closed and rechecked on 24 December 2026. **Open** means that no control
exists yet, and **partial** means that a gap remains.

## Reporting a problem

Please open a GitHub issue that asks for a private contact, and leave the
details of the weakness out of it.

## What is being protected

| Asset | Why it matters |
|---|---|
| The machine running the code | A laptop also holds personal and course work |
| Any other database it could reach | The harness drops tables and changes cluster-wide settings |
| The recorded results | The paper's claims rest on them |
| The repository and its workflows | They produce those results |
| The author's identity | It matters only for a venue with blind review |

The test database is not on the list. It holds generated rows and is deleted
after use.

## Principles

1. **The cluster is a laboratory instrument.** It has no passwords and no
   encryption, so it must only be reachable from the machine that runs it.
2. **A saved DQN model is a program.** Loading one can run code. Load only
   models that this project trained.
3. **Check the target before changing it.** The harness must recognize the
   cluster before it drops a table or changes a setting.
4. **Input is data, never a command.** This applies to SQL, to the shell and to
   workflow fields.
5. **Give each workflow the least access it needs.** None should use a stored
   secret or write to the repository.
6. **Doubtful data is marked, not repaired.** A flagged step can be
   investigated. A quietly corrected one cannot.

## Where trust changes hands

```
  person with write access --> GitHub Actions form --> shell on a runner
  PyPI, Docker Hub, GitHub --> packages, images, actions --> runner or laptop
  model file (.zip, .npz) ---> agent process
  agent process -------------> SQL as root --> CockroachDB in Docker
  local network -------------> published ports --> CockroachDB in Docker
  results/ ------------------> tables and figures --> paper
```

## Security threats

| # | Threat | What exists today | Status |
|---|---|---|---|
| S1 | Someone on the same network uses the cluster | Nodes run with `--insecure`, but Docker publishes the SQL and admin ports on `127.0.0.1` only. `test_cluster_parity.py` checks this | Controlled |
| S2 | A model file runs hostile code | `.npz` agents load with `allow_pickle=False`. DQN `.zip` files are unpickled by Stable-Baselines3 | **Partial** |
| S3 | The harness changes the wrong database | It connects to `127.0.0.1` only, and requires the exact set of regions before it writes | Controlled |
| S4 | A workflow field runs as a shell command | `experiments`, `sweep` and `train` pass fields as variables. `cluster-eval` and `cluster-pilot` paste most of them into the script | **Partial** |
| S5 | A dependency changes or is compromised | Minimum versions only, with no lockfile. Actions and base images are pinned by tag, not digest | **Open** |
| S6 | The repository is altered or leaks a secret | Workflows start by hand only and use no stored secrets. `main` is unprotected and secret scanning is off | **Partial** |
| S7 | Personal details are published | `anonymise.py` rewrites and then scans a copy. The public repository itself names the author | **Partial** |
| S8 | A helper script deletes the wrong folder | `anonymise.py` deletes nothing. It stops if the output folder is not empty or the archive already exists | Controlled |

**S1.** `--insecure` turns off encryption and authentication, so anyone who can
reach port 26257 can sign in as `root`. A GitHub runner is short-lived and this
matters little there. On a laptop using campus or cafe Wi-Fi it does matter.
`gen_cluster.py` therefore publishes each port to the local machine only, as
`127.0.0.1:26257:26257`. A cluster started from an older Compose file keeps its
open ports until it is recreated with `scripts/cluster.sh down` and then `up`.
Every program on the same machine can still sign in as `root`. On Linux, Docker
Engine versions before 28.0.0 can also let the local network reach ports
published this way, so use a newer version there.

**S2.** Several fields in the saved DQN models are Python pickles, which can run
any code when they are opened. The evaluation workflow downloads models only
from this repository's own runs, but nothing checks the file. *Next step:*
record a SHA-256 digest in the training manifest and compare it before loading.

**S3.** `resolve_stores` stops the run if the regions are missing, unexpected or
duplicated. The table name is checked against a fixed pattern, and the settings
module accepts only the five settings it manages. One effect remains by design:
a run leaves CockroachDB's rebalancing switched off. That is harmless on a
cluster that is about to be deleted, and harmful on any other.

**S4.** Only someone with write access can start these workflows, and that
person could already edit them, so the risk today is low. It grows if a
collaborator is added. *Next step:* pass the fields through `env:`, as
`experiments.yml` does, and add `permissions: contents: read` to the four
workflows that lack a permissions block.

**S5.** A new release can also change results without any attack, so a lockfile
supports reproducibility too. It is item 4 in [tech-debt.md](tech-debt.md).

**S6.** A pattern search of the current files found no tokens or private keys.
The history was not searched. *Next step:* turn on secret scanning with push
protection, and protect `main` from force pushes and deletion.

**S7.** On the date above the anonymiser's scan failed on seven files:
`paper/ccgrid.tex` and six run records that contain the repository's name. The
scan did its job, but a clean copy cannot be built until its rules cover them.
A venue that asks for author names does not need one.

**S8.** The script used to delete its output folder before writing, so a
mistyped path could destroy work. Now the output must be a new or empty folder.
To rebuild a copy, delete the old folder and its `.zip` file first, or give a
new name.

## Threats to the results

| # | Threat | What exists today | Status |
|---|---|---|---|
| R1 | The network delay was never applied | The cluster workflows ping region 1 against every other region and stop on a mismatch. A local run relies on `cluster.sh latency` | Controlled in CI |
| R2 | CockroachDB moves data by itself | Five settings are turned off and read back, and placement is compared after every action | Controlled |
| R3 | The machine sleeps or stalls during a measurement | The step is marked `suspect` and the episode ends with a failing exit code | Controlled |
| R4 | A node restarts during a run | The cluster workflows compare node health before and after, and print an error without failing the job | **Partial** |
| R5 | A licence limit slows the cluster | Each job builds a new cluster, well inside the seven days before throttling. No code detects throttling | **Partial** |
| R6 | A choice is tuned on test seeds | The configuration rejects overlapping training and evaluation seeds. Which test seeds are used up is recorded by hand | **Partial** |
| R7 | The agent exploits a fault in the simulator | Exact and randomized tests of the model, and a repeat of the comparison on CockroachDB | Controlled |
| R8 | Results come from uncommitted code | The simulator manifest records the commit and whether files had changed | Controlled for simulator runs |

**R3.** [harness-architecture.md](harness-architecture.md) says that a sleeping
machine's sample is discarded. The code marks it instead, and the summary still
averages it. An episode with any suspect step should therefore not be cited.

**R5.** The same document asks for a throttling check on every step. It has not
been written. This is acceptable while no cluster lives longer than one job.

## Accepted risks

- **Root in the database, and `NET_ADMIN` in the containers.** The first is
  needed to move shards, and the second to inject delay.
- **The world map loads tiles from CARTO.** Opening `atlas.html` shows CARTO the
  viewer's address. The page sends no project data.
- **No defense against a malicious maintainer.** The project has one.

## Keeping this current

Update the tables in the same change that closes a gap or opens a boundary, for
example a new workflow, port, file format or outside service. Recheck every
status before a paper submission.
