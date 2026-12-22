# Snowflake

The same project builds and serves on Snowflake: dbt builds your models in a
Snowflake schema, ml writes the predictions next to them, and `ml dev`, `ml query`
and `ml mcp` read your metrics from there.

**Status.** This support was built and tested without a Snowflake account. The
tests use fake connections with every real one blocked, and `dbt parse` and
`dbt compile` ran against a generated Snowflake profile with no connection. No
query has run on Snowflake yet. [The checklist](#checklist-for-your-first-account)
at the end is what to try first on a real account.

## Install the extra

Snowflake needs packages that DuckDB-only installs don't (about 158 MB, mostly
pyarrow). Install ml with the `snowflake` extra (running the installer again
upgrades an existing install):

```bash
curl -LsSf https://metric-layer.github.io/install.sh | ML_EXTRAS=snowflake sh
```

The extra adds dbt-snowflake 1.12.6 or later, snowflake-connector-python 5.4 or
later (with pandas) and dlt's Snowflake destination. Connector 4.x can't be used: it
would downgrade pandas to 2.x.

One warning is expected and harmless:
`The package snowflake-connector-python==5.4.0 does not have an extra named secure-local-storage`.
dbt-snowflake still asks for that extra, but connector 5.x keeps tokens in the
operating system's credential store by itself.

Without the extra, a Snowflake target says so:
`Snowflake targets need the snowflake extra. Re-run the installer with ML_EXTRAS=snowflake.`

## Set up the account once

ml uses two identities:

- a **builder**, which writes: `ml build` and `ml ingest` sign in as it (in the cloud,
  only inside the isolated build job);
- a **reader**, which only selects: `ml dev`, `ml query`, `ml mcp`, `ml check` and the
  cloud's API sign in as it. Its role is what keeps dashboards and AI tools from
  changing anything: metric SQL and SQL blocks run with what the reader can read,
  one statement at a time, with a statement timeout.

Make a key pair for each (an encrypted PKCS#8 RSA key; dbt refuses old 3DES keys):

```bash
openssl genrsa 2048 | openssl pkcs8 -topk8 -v2 aes-256-cbc -inform PEM -out builder_key.p8
openssl rsa -in builder_key.p8 -pubout -out builder_key.pub
```

Then run this as SYSADMIN and SECURITYADMIN. The names are examples: use your own.

```sql
use role sysadmin;
create warehouse if not exists ML_WH warehouse_size = xsmall auto_suspend = 60 auto_resume = true initially_suspended = true;
create database if not exists ANALYTICS;

use role securityadmin;
create role if not exists ML_BUILDER;   -- ml build and ml ingest
create role if not exists ML_READER;    -- ml dev, ml query, ml mcp and the cloud's API
grant role ML_BUILDER to role sysadmin; -- admins can still manage what it creates
grant usage on warehouse ML_WH to role ML_BUILDER;
grant usage, create schema on database ANALYTICS to role ML_BUILDER;   -- it creates ML_DEV, ML_DEV_PREDICTIONS…

grant usage on warehouse ML_WH to role ML_READER;
grant usage on database ANALYTICS to role ML_READER;
-- The builder creates each environment's schemas later, so the reader gets future grants:
grant usage on future schemas in database ANALYTICS to role ML_READER;
grant select on future tables in database ANALYTICS to role ML_READER;
grant select on future views in database ANALYTICS to role ML_READER;
-- Objects that already exist need: grant select on all tables in schema ANALYTICS.<schema> to role ML_READER;

create user if not exists ML_BUILD_SVC type = service default_role = ML_BUILDER default_warehouse = ML_WH
  rsa_public_key = '<builder public key, without the header lines>';
create user if not exists ML_READ_SVC type = service default_role = ML_READER default_warehouse = ML_WH
  rsa_public_key = '<reader public key>';
grant role ML_BUILDER to user ML_BUILD_SVC;
grant role ML_READER to user ML_READ_SVC;
alter user ML_READ_SVC set statement_timeout_in_seconds = 300;
-- dbt's sessions use the builder's own defaults (see "Time zone and weeks" below):
alter user ML_BUILD_SVC set timezone = 'UTC' week_start = 1;
```

Notes on the grants:

- Future grants apply to objects made later, including the tables dbt replaces with
  `create or replace` on every build.
- If a schema has future grants of its own for the same kind of object, the
  database-level ones don't apply there.
- A managed-access schema needs its owner, or MANAGE GRANTS, to grant.
- Instead of future grants you can give dbt `+grants: {select: ["ML_READER"]}` in
  `dbt_project.yml`.
- If an admin makes the predictions schema instead of the builder:
  `grant usage, create table, create stage, create file format on schema ANALYTICS.ML_DEV_PREDICTIONS to role ML_BUILDER`.
  Without CREATE STAGE and CREATE FILE FORMAT, ml writes predictions with INSERTs
  instead (slower, fine for prediction-sized tables).
- The reader's connection needs no default database or schema: every table in the
  SQL ml runs is fully qualified.

## Point ml at it

Add a target to `ml.yml`. Every setting can also come from `SNOWFLAKE_<SETTING>`,
which wins, and the whole block is optional: `--target snowflake` works from the
variables alone.

```yaml
targets:
  snowflake:
    type: snowflake
    account: acme-analytics     # orgname-accountname; the legacy xy12345.us-east-1 works too
    database: ANALYTICS
    schema: ML_DEV              # predictions go in ML_DEV_PREDICTIONS
    warehouse: ML_WH
    role: ML_BUILDER
    user: ML_BUILD_SVC
    authenticator: key_pair     # key_pair, pat, workload_identity, oauth or password (warned)
    threads: 8                  # dbt's threads
    statement_timeout: 300      # seconds
    pool: 4                     # connections ml dev, ml query and ml mcp use
```

Secrets never go in `ml.yml`; writing one is an error that names the variable to
use. Set them in your environment:

| Variable | What it holds |
|---|---|
| `SNOWFLAKE_PRIVATE_KEY_PATH` | the key file (key pair, the default) |
| `SNOWFLAKE_PRIVATE_KEY` | or the key's PEM text, from a secret manager |
| `SNOWFLAKE_PRIVATE_KEY_PASSPHRASE` | the key's passphrase |
| `SNOWFLAKE_TOKEN` | a programmatic access token, an OAuth token, or an OIDC token for workload identity |
| `SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER` | `AWS`, `AZURE`, `GCP` or `OIDC`, with `SNOWFLAKE_AUTHENTICATOR=workload_identity` |
| `SNOWFLAKE_PASSWORD` | works, with a warning (below) |
| `SNOWFLAKE_READER_*` | the reader's own settings and secret, for example `SNOWFLAKE_READER_USER`, `SNOWFLAKE_READER_ROLE`, `SNOWFLAKE_READER_PRIVATE_KEY_PATH` |

Choose the target with `--target snowflake`, or `ML_TARGET=snowflake`, or
`target: snowflake` in `ml.yml`. `ml targets` shows what each setting resolved to
and where it came from, with secrets only as `set` or `missing`; it never signs in.
See [targets.md](targets.md).

### Sign-in methods

| `authenticator` | What you set | Notes |
|---|---|---|
| `key_pair` (default) | `SNOWFLAKE_PRIVATE_KEY_PATH` or `SNOWFLAKE_PRIVATE_KEY`, and `SNOWFLAKE_PRIVATE_KEY_PASSPHRASE` | The usual method for service users. ml decrypts the key itself, so a wrong passphrase is a clear message before anything connects. |
| `pat` | `SNOWFLAKE_TOKEN` | Programmatic access token: `alter user … add programmatic access token <name> role_restriction = '<role>' days_to_expiry = <n>`. A SERVICE user can use one only when a network policy applies to it. |
| `workload_identity` | `SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER`, and `SNOWFLAKE_TOKEN` for `OIDC` | No stored secret: the identity of the machine or job signs in. The user is named by the identity, so `SNOWFLAKE_USER` may be left out. |
| `oauth` | `SNOWFLAKE_TOKEN` | A token you already have. |
| `password` | `SNOWFLAKE_PASSWORD` | Works, with a warning: Snowflake is turning passwords off for service users during 2026, and SERVICE users can't use one at all. |

Which identity signs in:

- `ml build` and `ml ingest`: always `SNOWFLAKE_*`, the builder.
- `ml dev`, `ml query`, `ml mcp` and `ml check`: `SNOWFLAKE_READER_*` when any such
  variable is set, each reader setting falling back to the builder's non-secret one
  (account, database, schema…); otherwise `SNOWFLAKE_*`. The reader's secret only
  ever comes from `SNOWFLAKE_READER_*`. Set `SNOWFLAKE_READER_ROLE` too: without it
  the reader asks for the builder's role, which Snowflake refuses unless the reader's
  user holds it, and it shouldn't.

## Build

```bash
ml build --target snowflake
```

Under its first line it says where it builds, as whom, and where each setting came from:
`Target snowflake · ANALYTICS.ML_DEV as ML_BUILD_SVC (schema from SNOWFLAKE_SCHEMA, the rest from ml.yml)`.

What happens:

1. ml writes `data/dbt/profiles.yml` for this run. It holds only `env_var()`
   references, never a value: ml sets `SNOWFLAKE_ACCOUNT` and the other settings for
   dbt from what it resolved (`ml.yml` values included), and moves the builder's
   secrets to `DBT_ENV_SECRET_*` names, which dbt accepts only in `profiles.yml` and
   hides in its errors. The reader's variables are left out of dbt's environment, so no
   model can read a secret with `env_var()`. dbt runs with
   `--profiles-dir data/dbt --target snowflake`.
2. dbt builds your models in the target's schema (`ANALYTICS.ML_DEV`).
3. Each prediction is written to `<SCHEMA>_PREDICTIONS` (`ML_DEV_PREDICTIONS`):
   loaded into `<NAME>__ML_NEW`, then put in place with one
   `create or replace table … copy grants as select *`, so readers see the old rows
   or the new ones, never none, and keep their grants. Names are unquoted, so
   Snowflake stores them in upper case and dbt and MetricFlow find them. Then dbt
   builds the models that read the predictions.
4. The check step runs every metric, as on DuckDB.
5. The built metrics and `build.json` go to `data/targets/snowflake/`, which is what
   `ml dev`, `ml query`, `ml mcp` and bundles read.

**A Snowflake build writes in place.** There is no new file to swap in, as there is
on DuckDB, so a build that fails half-way can leave some new tables next to old ones.
The metrics `ml dev` serves stay those of the last build that passed, and the build
says so instead of `Nothing was changed.`:
`Some tables in ANALYTICS.ML_DEV were already rebuilt; ml dev still serves the last build's metrics. Fix the problem and build again.`
When dbt started a model that then failed (dbt replaces a table before its grants and
hooks run), or was stopped while it ran, it says `may already have been rebuilt`. All-or-nothing
Snowflake builds (building into copies of the schemas, then swapping them) are
planned as a separate step.

**Building part of the pipeline.** `ml build --select …` (or `--exclude`) builds the
selected models in place, as every Snowflake build does, so it needs no earlier build
on the same machine: a cloud run, which starts from a fresh checkout, can run it.

**Today.** ml passes today, in the project's time zone, to dbt as the variable
`ml_today`, and the template's models read it through the `ml_today()` macro, so the
sample data ends on the same day on every warehouse. The template's sample models
use dbt's cross-database macros (`dbt.generate_series`, `dbt.dateadd`,
`dbt.datediff`) and plain arithmetic, so the same files build on DuckDB and Snowflake.

### Time zone and weeks

ml's own sessions (queries, predictions, checks) set `TIMEZONE` to the project's zone
and `WEEK_START=1`, so weeks start on Monday, as on DuckDB. dbt's sessions use the
builder user's defaults instead, which is why the setup above sets them on
`ML_BUILD_SVC`. Set its `timezone` to your project's zone if your models use
`current_date` or `current_timestamp`; models that use `ml_today()` don't depend on it.

## Serve

`ml dev`, `ml query` and `ml mcp` sign in as the reader, lazily, and keep a pool of
up to `pool` connections (4 by default) per project, each running one query at a
time: a dashboard's 20 or so queries take turns on them instead of signing in for
each. Every session sets:

| Setting | Value | Why |
|---|---|---|
| `QUERY_TAG` | `ml` | find ml's queries in `QUERY_HISTORY` |
| `STATEMENT_TIMEOUT_IN_SECONDS` | `statement_timeout` (300) | a runaway query stops |
| `MULTI_STATEMENT_COUNT` | 1 | SQL can't chain a second statement |
| `WEEK_START` | 1 | weeks start on Monday |
| `TIMEZONE` | the project's zone | "today" is the same everywhere |

Results come back shaped as on DuckDB: lower-case column names, metrics as numbers,
dates as dates. A result whose download drops is fetched again once, without running
the query again. A query whose session expired or dropped (a session ends after four
idle hours) runs once more on a new session; a timed-out or cancelled one doesn't. A
download (a CSV of a block) signs in a session of its own for as long as it reads, so
it never holds one of the pool's; at most `pool` downloads run at once.

`SNOWFLAKE_TIMEZONE` and `SNOWFLAKE_QUERY_TAG` change these settings for the builder's
sessions and the reader's; `SNOWFLAKE_READER_TIMEZONE` and `SNOWFLAKE_READER_QUERY_TAG`
change them for the reader alone. `ml targets` shows each with where it came from. A
query tag can't hold template text (`{{`, `{%`, `{#`) or a backslash.

**Names.** MetricFlow writes column names without quotes, which Snowflake stores in
upper case (`GROSS_ADDS`); where ml wraps MetricFlow's SQL in its own (the build's
check, a dimension's values), it names those columns as Snowflake stores them. No
session setting changes how names resolve, so dbt projects that quote their table
names (`quoting: {identifier: true}`) work too.

**Bundles.** A Snowflake build's bundle holds no data: the metrics, the dashboards and
the account, database and schema it was built for. Whoever serves it brings the
reader's credentials, and they must name that same schema:
`This build was made for ANALYTICS.ML_DEV; this environment serves ANALYTICS.ML_PROD.`

## Environments

One repo can build into several schemas: each environment sets its own
`SNOWFLAKE_SCHEMA` (the environment wins over `ml.yml`), and the cloud does exactly
that for each of its environments. Each environment gets its own predictions schema
(`ML_PROD_PREDICTIONS`), and ingested data its own raw schemas (`ML_PROD_RAW_<SOURCE>`),
so two environments in one database never overwrite each other.

## Costs

Every dashboard block is a query on your warehouse. A suspended warehouse adds a few
seconds and bills its minimum when it resumes; Snowflake's result cache answers
repeated queries while the data is unchanged. `auto_suspend = 60` keeps idle time
cheap. Check `WAREHOUSE_METERING_HISTORY` after a session with `ml dev`.

## When something goes wrong

| You see | What to do |
|---|---|
| `Snowflake needs SNOWFLAKE_USER and SNOWFLAKE_PRIVATE_KEY_PATH (or SNOWFLAKE_PRIVATE_KEY).` | Set the variables named; `ml targets` shows what is set. |
| `Can't read the Snowflake private key of ML_BUILD_SVC: SNOWFLAKE_PRIVATE_KEY_PASSPHRASE doesn't decrypt it.` | Check the passphrase. |
| `Snowflake refused the sign-in as ML_READ_SVC to acme-analytics: …` | The rest of the line is Snowflake's reason: a wrong key, an expired token, a user without the role. |
| `Snowflake refused to write ANALYTICS.ML_DEV_PREDICTIONS.PREDICTED_GROSS_ADDS: …` | The builder's role needs the grants above. |
| `This query took longer than 300 s, so it was stopped.` | Narrow the dates or the split, or raise `statement_timeout`. |
| `Snowflake cancelled this query: …` | Someone or something (a resource monitor, an admin) cancelled it in Snowflake; run it again. |
| `The connection to Snowflake as ML_READ_SVC was lost: …` | The network, or a session Snowflake ended. `ml dev`, `ml query` and `ml mcp` have already tried once more on a new session; a build doesn't, so run it again. |
| `Snowflake didn't let ML_READ_SVC (role ML_READER) do this: …` | A missing grant: the setup above has what each role needs. |
| `Snowflake has no warehouse to run this query: …` | The warehouse is suspended without auto-resume, or the role can't use it. |
| `Only one SELECT statement can run here.` | Serving runs one SELECT at a time. |
| `Signing in to Snowflake with a password.` (a warning) | Switch to a key pair or a token. |

## Checklist for your first account

Nothing below has been run yet. Each step says what to expect.

1. **Setup.** Run the SQL in [Set up the account once](#set-up-the-account-once) as
   SECURITYADMIN and SYSADMIN, with two key pairs (builder and reader). Check each key
   with `desc user ML_BUILD_SVC` (`RSA_PUBLIC_KEY_FP`).
2. **Install** ml with the snowflake extra on Python 3.14 and on 3.12. Expect only the
   `secure-local-storage` warning.
3. **Build** with the builder's variables (key pair from a file):
   `ml setup demo && cd demo && ml build --target snowflake`. Expect the seeds, 4
   models, the prediction and `3/3 check`. Then in Snowsight: `ANALYTICS.ML_DEV` and
   `ANALYTICS.ML_DEV_PREDICTIONS` exist, names are upper case, and
   `PREDICTED_GROSS_ADDS` has 140 rows (5 brands × 28 days).
4. **Query** with the reader's variables:
   `ml query gross_adds --by brand__name --grain week --last 28`, then the same with
   `--sql`. Run that SQL in Snowsight and compare. Compare with a DuckDB build of the
   same template on the same day (`ML_TODAY` fixes the day): the data is deterministic,
   so the numbers should match.
5. **Week starts:** every `metric_time__week` is a Monday.
6. **`ml dev --target snowflake`:** open the growth dashboard, change the filters, try a
   value with a quote in it. In `QUERY_HISTORY`, the queries have `QUERY_TAG = 'ml'`
   and share a few sessions across the blocks.
7. **The reader can't write:** as the reader, `create table` fails, and
   `ml build --target snowflake` with the reader's credentials fails with a readable
   message.
8. **Grants survive rebuilds:** run `ml build --target snowflake` again; the reader can
   still select every table (future grants and `copy grants`).
9. **Two environments:** build with `SNOWFLAKE_SCHEMA=ML_PROD` too. The `ML_DEV` tables
   are untouched, and each environment's prediction tables are separate.
10. **Sign-in variants:** the key from `SNOWFLAKE_PRIVATE_KEY` (PEM text); a
    programmatic access token (a SERVICE user needs a network policy and a role
    restriction); workload identity from a GCP workload; a password on a SERVICE user,
    which should fail with a clear message.
11. **Account forms:** `orgname-accountname` and the legacy locator
    (`xy12345.us-east-1`, or your account's own) both connect.
12. **Failure messages:** a wrong passphrase, an expired token, a missing USAGE grant, a
    suspended warehouse with auto-resume off, and a statement timeout (set
    `SNOWFLAKE_STATEMENT_TIMEOUT=1` and run a big query).
13. **Larger results:** a high-cardinality dimension's values, and a daily query over
    years.
14. **Cost:** check `WAREHOUSE_METERING_HISTORY` after a dashboard session; reloads
    should hit the result cache.

## What was tested without an account

- The profile ml writes, for every sign-in method (key pair from a file and from PEM
  text, token, OAuth, workload identity, password): only `env_var()` references, the
  right dbt authenticator, and secrets moved to `DBT_ENV_SECRET_*` names; no Snowflake
  secret reaches dbt under its plain name, on any target.
- `dbt parse` and `dbt compile` of the template against that profile, in a process
  where every Snowflake connection and every outside socket is blocked: no connection
  attempted, and no secret in dbt's `target/` or `logs/`.
- Every template metric compiled to Snowflake SQL, reading `ANALYTICS.ML_DEV`, with
  `DATEADD` for date arithmetic, and filters written the same as on DuckDB.
- The connector's own settings parser (5.4) accepts ml's connection settings for every
  method; an encrypted key decrypts, and a wrong passphrase says so; every account form.
- The warehouse on fake connections: the pool, result shapes, timeouts, cancellations,
  lost and expired sessions, refusals, the one-SELECT rule, downloads, the
  dropped-download retry, and the SQL of both ways of writing predictions (the
  connector's real `write_pandas`, and the INSERT path).
- The portable template SQL builds on DuckDB.
