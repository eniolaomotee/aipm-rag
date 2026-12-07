# A dedicated read-only database role for serving

The PM Assistant only reads. By default it connects as the project's own database user (`DB_USER`), which owns the databases and can do anything to them; the connection is made read-only, but a session can switch that setting off again. A dedicated role that has been granted nothing except `SELECT` closes that gap: PostgreSQL then refuses a write whatever the session does.

> **The SQL on this page is a proposed administrative operation. It has not been run, and nothing in this repository runs it.** A person with administrative access to the PostgreSQL server must review it and execute it by hand. Until then, serving keeps working as before with the project's own user.

## What serving needs

`aipm_rag.serving` and the retrieval pipeline issue only `SELECT` statements, on five tables:

- `source_documents`
- `document_versions`
- `chunks`
- `chunk_embeddings`
- `embedding_models`

`tests/test_serving_credentials.py` records every statement a serving pipeline sends and fails if one is not a `SELECT` or touches another table.

Nothing else is needed. No sequence is read, `alembic_version` is not read, and nothing is created. The pgvector operators used by vector search are functions that every role may already execute.

Steps 1 and 2 are mandatory: without them the role does not pass the startup check described below. Step 3 is optional.

## 1. Create the role (mandatory)

Run as a PostgreSQL superuser, or a role with `CREATEROLE`. The project's own user normally has neither.

```sql
CREATE ROLE aipm_serving
    LOGIN
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    NOINHERIT
    CONNECTION LIMIT 10;

-- Extra protection, not the boundary: a session can turn this off, and the
-- grants below are what actually stop a write.
ALTER ROLE aipm_serving SET default_transaction_read_only = on;
```

Set the password with psql's `\password`, which prompts for it and sends only a hash, so the password is in neither the shell history nor the server log:

```
\password aipm_serving
```

Avoid `CREATE ROLE ... PASSWORD '...'` and `ALTER ROLE ... PASSWORD '...'` for that reason.

## 2. Grant read access to the knowledge database (mandatory)

Run while connected to `aipm_rag_knowledge`, as its owner or a superuser.

```sql
GRANT CONNECT ON DATABASE aipm_rag_knowledge TO aipm_serving;
GRANT USAGE ON SCHEMA public TO aipm_serving;

GRANT SELECT ON
    source_documents,
    document_versions,
    chunks,
    chunk_embeddings,
    embedding_models
TO aipm_serving;
```

Deliberately absent:

- `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE`, `REFERENCES`, `TRIGGER`;
- any grant on a sequence or on `alembic_version`;
- `CREATE` on the schema or the database;
- `ALTER DEFAULT PRIVILEGES`. A table added by a later migration is not readable by this role until someone grants it, on purpose.

These three statements change nothing for any existing role.

## 3. Close what every role inherits from PUBLIC (optional, decide separately)

Serving starts without this step. It logs a warning for each of the two items below that is still open, and does not refuse.

PostgreSQL grants some things to `PUBLIC`, meaning every role, and a new role gets them without being granted anything. On a server with default settings these are, for each database:

- `CONNECT`, so `aipm_serving` could open a connection to the benchmark database `aipm_rag`. It could not read a table there, because tables are private to their owner, but it could see table names and sizes in the catalogue.
- `TEMPORARY`, so it could create temporary tables in `aipm_rag_knowledge`. Read-only transactions do not prevent that.

Removing them means changing what `PUBLIC` has, which affects every other role on the server, not only this one:

```sql
REVOKE CONNECT ON DATABASE aipm_rag FROM PUBLIC;
REVOKE TEMPORARY ON DATABASE aipm_rag_knowledge FROM PUBLIC;
```

Who is affected:

- The owner of each database keeps every privilege. Ingestion, migrations, evaluation and the test suite are unaffected.
- Superusers are unaffected.
- Every other login role loses the ability to connect to `aipm_rag` and to create temporary tables in `aipm_rag_knowledge`. List them first and confirm none of them is meant to use these databases:

  ```sql
  SELECT rolname FROM pg_roles
  WHERE rolcanlogin AND NOT rolsuper AND rolname !~ '^pg_';
  ```

  A role that has no grant on any table in `aipm_rag` could not read it before either, so for such a role the revoke takes away nothing it could use.

If changing `PUBLIC` is not acceptable, the alternative that affects no existing role is a `reject` line for `aipm_serving` on `aipm_rag` in `pg_hba.conf`, placed above the general rules, followed by a configuration reload. It lives outside SQL and has to be repeated on every server.

The same reasoning applies to `aipm_rag_test` and to any unrelated database on the same server.

### Decision for this project's server: step 3 is not applied

The PostgreSQL server this project runs on is shared with other projects. Step 3 and the `pg_hba.conf` alternative both change server-wide settings, so neither has been applied, deliberately. The serving role therefore keeps two privileges that it inherits from `PUBLIC`, like every other role on the server:

| Inherited from `PUBLIC` | What it allows | What it does not allow |
|---|---|---|
| `TEMPORARY` on `aipm_rag_knowledge` | Creating temporary tables, private to its own session and gone when it ends. | Changing or adding anything in the corpus. |
| `CONNECT` on `aipm_rag` | Opening a connection and seeing object names in the catalogue. | Reading or changing any table: the role holds no privilege on any object there. |

These are accepted, and they are accepted only in that form. Startup logs a warning for each and continues. The same privilege granted to the role directly, or reached through membership of another role, is not accepted: membership fails the startup check, and a direct grant fails the role test below.

## Configure serving to use the role

| Variable | Meaning |
|---|---|
| `SERVING_DB_USER` | The serving role, for example `aipm_serving`. |
| `SERVING_DB_PASSWORD` | Its password. |
| `AIPM_ENV` | `development` (the default, also when unset or empty) or `production`. Case and surrounding spaces are ignored. Any other value, such as `prod`, is refused at startup, so a misspelling cannot turn production into development. |

Put them in `.env` (which is not committed) or in the serving process's environment.

### Development and production

`AIPM_ENV` says which environment this is. It is never inferred from which credentials are present.

| | Neither credential | Only one, or one empty | Both |
|---|---|---|---|
| `development` | Connects as `DB_USER`. Logs a warning that privileges have not been verified. | Refuses to start. | Connects as the role; privileges verified, and startup refused if they fail. |
| `production` | Refuses to start. | Refuses to start. | Connects as the role; privileges verified, and startup refused if they fail. |

Every refusal is a `ServingConfigurationError`, raised before any connection is made except where the privilege check itself fails. There is no fallback: if the dedicated role is missing, half-configured or over-privileged, serving does not try `DB_USER` instead.

Set `AIPM_ENV=production` on any deployment other people use. Development mode exists so that the project runs on one machine before an administrator has created the role.

### The credentials

- **Both set:** serving connects as that role. `DB_HOST` and `DB_PORT` are still used; `DB_USER`, `DB_PASSWORD` and `DB_NAME` are not needed, so a host that only serves does not have to hold the project's own credentials.
- **Neither set:** in development, serving connects as `DB_USER`, exactly as before. In production it refuses to start.
- **Only one set:** serving refuses to start with a configuration error (exit status 5 from `scripts.ask`). It does not fall back to `DB_USER`, because that would quietly serve with the more powerful user. An empty value counts as not set.

Everything else is unchanged: the database is fixed to `aipm_rag_knowledge`, the benchmark database is refused by name, the connection is opened read-only and that is verified, and only approved documents are searched.

No user name, password or host appears in an error raised by `aipm_rag.serving`. A failed connection is reported as `Cannot connect to database '...'` with the type of the underlying error; the driver's own message, which can name the user and host, is not included.

## The startup check

Setting `SERVING_DB_USER` does not by itself make the connection safe: the variable could name any role. So whenever the two variables are set, in development or production, serving asks PostgreSQL what the connected role can actually do, after connecting and before anything is retrieved, and refuses to start unless every line below holds.

The questions are put to PostgreSQL's own functions (`has_table_privilege`, `has_schema_privilege`, `has_database_privilege`, `has_sequence_privilege`, `pg_has_role`) and catalogues. They report effective access: a grant to the role, a grant to `PUBLIC`, a privilege inherited through membership, ownership and superuser status all count. The role's name plays no part.

| Checked | Required |
|---|---|
| Role attributes | Not a superuser; no `CREATEDB`, `CREATEROLE`, `REPLICATION` or `BYPASSRLS` |
| Membership | A member of no other role, directly or indirectly. A member can take on the other role's privileges, even with `NOINHERIT`. |
| Database `aipm_rag_knowledge` | Has `CONNECT`; does not own it; no `CREATE` |
| Schema `public` | Has `USAGE`; does not own it; no `CREATE` |
| The five serving tables | Each exists; has `SELECT` on the whole table; does not own it |
| Every table and view in the schema | No `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE`, `REFERENCES` or `TRIGGER`, including on single columns; owns none; cannot read any beyond the five |
| Every sequence in the schema | No `USAGE`, `SELECT` or `UPDATE`; owns none |

These are the minimum privileges: `CONNECT` on the database, `USAGE` on the schema, `SELECT` on five tables, and nothing else. Steps 1 and 2 produce exactly that.

Two things are reported as warnings in the log and do not stop serving:

- the role can create temporary tables in the database;
- the role holds `CONNECT` on the benchmark database `aipm_rag`.

Both come from `PUBLIC` on a server with default settings, so a role created by steps 1 and 2 alone has them. Refusing to start over them would make step 3 compulsory, and step 3 changes what every other role on the server can do. That is left as an administrator's decision. The benchmark warning also cannot see a `pg_hba.conf` rule, so it can appear even when the alternative to step 3 is in place. Whatever the role can do, serving itself never connects to `aipm_rag`: the name is refused in code.

The project's own user is not checked. In development, when the two variables are not set, serving connects as `DB_USER` as before and logs that its privileges have not been verified. That user owns the database and would fail most lines of the table above, which is why production does not allow it.

### When the check fails

Serving raises `ServingConfigurationError` and no pipeline is built; `scripts.ask` prints `Configuration error: ...` and exits with status 5. The message lists every problem found, for example:

```
The serving database role is not restricted to reading the serving tables:
it can create databases (CREATEDB); it has INSERT, UPDATE on 'chunks'.
Refusing to serve. See docs/serving-role.md.
```

It never contains the role's name, the password or the host. If the check itself cannot be run, serving also refuses to start.

| Message | Likely cause | Fix, by an administrator |
|---|---|---|
| `it is a superuser`, `it can create databases`, `it can create roles`, `it can replicate`, `it can bypass row-level security` | The role was created with, or later given, that attribute; or `SERVING_DB_USER` names the wrong role. | `ALTER ROLE aipm_serving NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;` |
| `it is a member of N other role(s)` | The role was granted another role, perhaps a predefined one such as `pg_read_all_data`. | `\du aipm_serving` to list them, then `REVOKE <role> FROM aipm_serving;` |
| `it owns ...` | `SERVING_DB_USER` names the project's own user, or a migration was run as the serving role. | Use a separate role; ownership stays with the project's user. |
| `it has INSERT, ... on '...'`, `it can read '...'`, `it has ... on the sequence '...'` | A broad grant such as `GRANT ALL ON ALL TABLES`, a default privilege, or a grant to `PUBLIC`. | `\dp` in psql shows who holds what. `REVOKE ... FROM aipm_serving;` or, if the grant was to `PUBLIC`, from `PUBLIC`. |
| `it can create objects in the schema 'public'`, `it can create schemas in the database` | `CREATE` was granted to the role or to `PUBLIC`. Databases upgraded from PostgreSQL 14 or earlier often still grant `CREATE` on `public` to `PUBLIC`. | `REVOKE CREATE ON SCHEMA public FROM PUBLIC;` |
| `it lacks CONNECT`, `it lacks USAGE`, `it lacks SELECT on '...'` | Step 2 was not run, was run in another database, or a table was added or recreated since. | Run step 2 again while connected to `aipm_rag_knowledge`. |
| `the table '...' does not exist` | The database has not been migrated. | Migrate it as the project's user. |
| `AIPM_ENV is 'production', which requires a dedicated serving role` | Production with neither credential set. | Create the role and set both variables. |
| `AIPM_ENV must be 'development' or 'production'` | A misspelt or unsupported value. | Correct the value. |
| `could not be checked` | The connection failed during the check. | Check that the server is reachable and try again. |

To see what the role holds, connect as an administrator and run:

```sql
SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
FROM pg_roles WHERE rolname = 'aipm_serving';

SELECT table_name, privilege_type
FROM information_schema.role_table_grants
WHERE grantee IN ('aipm_serving', 'PUBLIC') AND table_schema = 'public'
ORDER BY 1, 2;
```

## Check the role

Opt-in, and skipped in a normal run:

```
AIPM_SERVING_ROLE_TEST=1 uv run pytest tests/test_serving_role.py -v
```

With `SERVING_DB_USER` and `SERVING_DB_PASSWORD` set, it connects as the role, which runs the startup check for real, and then confirms separately that it can read the five tables and no others, holds no write, sequence or create privilege, owns nothing, belongs to no other role, is read-only by default, has no privileges on future tables and reaches `aipm_rag` only as `PUBLIC` does. It only reads: privileges are looked up with PostgreSQL's own functions and no write is attempted.

This test is stricter than startup. For the two privileges inherited from `PUBLIC` it reads the databases' access lists and confirms that each comes from `PUBLIC` and not from a grant to the role or from membership of another role; it fails if startup would warn about anything else. Where the role can connect to `aipm_rag`, it also confirms, using privilege lookups only, that the role can read, change, create and own nothing there. The test passes whether or not step 3 has been applied.

## Rotate the password

1. As an administrator, run `\password aipm_serving` in psql and enter the new password.
2. Update `SERVING_DB_PASSWORD` where the serving process reads it.
3. Restart the serving process.

PostgreSQL keeps one password per role, so new connections fail between steps 1 and 3; connections already open keep working until they close. To end them at once:

```sql
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'aipm_serving';
```

## Ingestion and administration stay separate

| Work | Credentials | Access |
|---|---|---|
| Serving (`aipm_rag.serving`, `scripts.ask`) | `SERVING_DB_USER`, `SERVING_DB_PASSWORD` | `SELECT` on five tables of `aipm_rag_knowledge` |
| Ingestion, migrations, evaluation, tests | `DB_USER`, `DB_PASSWORD` | The project's own user, as before |
| Creating roles, changing grants | A PostgreSQL administrator, by hand | Never stored in this project |

Only `aipm_rag.serving` reads the `SERVING_DB_*` variables. Ingestion, Alembic and the evaluation scripts never use them, and the serving role cannot ingest, migrate or approve a document. Do not set `DB_USER` to the serving role: ingestion and the tests need to write.

## Remove the role

Run while connected to `aipm_rag_knowledge`:

```sql
DROP OWNED BY aipm_serving;  -- removes its grants; it owns no objects
DROP ROLE aipm_serving;
```

Then unset both `SERVING_DB_*` variables. Step 3, if it was applied, is undone with `GRANT CONNECT ON DATABASE aipm_rag TO PUBLIC;` and `GRANT TEMPORARY ON DATABASE aipm_rag_knowledge TO PUBLIC;`.
