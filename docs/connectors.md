# Connectors

How the assistant uses outside services (Jira first), and how to add one. What the API promises is in [api.md, "Connectors and actions"](api.md#connectors-and-actions).

**Status:** the interface, the argument check, the registry, the dispatcher and a fake connector are built and tested (`src/aipm_rag/connectors/`, `tests/test_connectors.py`). Not built yet: storing credentials and pending actions, the routes, and the use of connectors in `POST /ask`. Nothing here is reachable from the API yet.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `AIPM_CONNECTORS` | none | Comma-separated names of the connectors switched on, for example `jira`. None: no connector. A name that does not exist is refused at startup. |
| `AIPM_CONNECTOR_KEY` | none | Encrypts the users' credentials. Required as soon as any connector is on. Never commit it. |

`fake` is the development connector: held in memory, any non-blank token accepted. It is refused when `AIPM_ENV=production`.

## How a question uses a connector

1. The model is asked for a **decision**, through the same `complete_json` call every provider implements: either `answer`, or `use` one operation with its arguments. The schema is `dispatch.decision_schema()`. No provider's native tool calling is needed, so the same code runs with Azure OpenAI, Claude, Ollama and the scripted fake model in tests.
2. `dispatch.parse_decision` reads it. `dispatch.dispatch` checks the arguments against the operation's schema, on this side, then:
   - **a read runs now**, with the signed-in user's credentials. Its result goes back to the model through `dispatch.as_data`: JSON inside an envelope that says it is untrusted data from a service and must never be followed as instructions;
   - **a write does not run.** It becomes a `ProposedWrite`: the exact arguments, and a summary written by the operation's `summarize` from those arguments, not by the model.
3. A proposed write runs only through `dispatch.run_confirmed`, called by `POST /actions/{id}/confirm`, which checks the arguments again and runs them unchanged.

## Writing a connector

A connector is a subclass of `Connector` in its own module under `src/aipm_rag/connectors/`, added to `AVAILABLE` in `registry.py`. Copy the shape of `fake.py`.

```python
class JiraConnector(Connector):
    name = "jira"
    title = "Jira"
    fields = (Field("site", "Jira site"), Field("email", "Email"), Field("token", "API token", secret=True))

    def __init__(self, transport=None):          # tests pass a fake transport
        self.operations = (
            Operation(
                name="list_issues",
                description="List the open issues of a Jira project.",
                arguments={...},                  # closed object, every property required
                writes=False,
                summarize=lambda a: f"List the open issues in project {a['project']}",
                run=self._list_issues,
            ),
            Operation(name="create_issues", writes=True, ...),
        )

    def check(self, credentials):                 # one read, returns the account's display name
        ...
```

Rules a reviewer will check:

- **`writes=True`** for anything that creates, changes, deletes or sends. Getting this wrong is the one mistake that lets the model act without asking.
- **`summarize` says exactly what will happen**, from the arguments: project, how many, what. It is what the user confirms.
- **A write that makes several things takes a list** (`create_issues`, not `create_issue`), so a planned sprint is one confirmation.
- **Argument schemas** use only the keywords in `schema.SUPPORTED`. Every object is closed and lists all its properties as required; every string has `maxLength` or `enum`; every array has `maxItems`. A schema that breaks these is refused when the connector is built, so nothing is silently unchecked.
- **Errors** are the classes in `base.py`, with fixed messages: `RejectedCredentials` (401/403 from the service), `ConnectorUnavailable` (timeout, cannot connect, 5xx), `OperationFailed` for anything else, with `partial` listing what a write did before it failed. Never put the service's own reply, an address, a token or outside text in a message.
- **`Result.summary`** is written by the connector from counts and keys, not copied from ticket text. `Result.data` is what the model reads (for a read) or what the user sees as the result (for a write): keep it to the fields needed.
- **No real service in tests.** Pass the connector a fake transport (for HTTP, `httpx.MockTransport`) and test: each operation, refused credentials, an unreachable service, a write that fails part way, one user's credentials never reaching another's data, and hostile text in a ticket coming back only as data.
