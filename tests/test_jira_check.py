"""scripts/jira_check.py, against the fake Jira of the connector's tests."""

import pytest

from scripts.jira_check import main
from test_jira_connector import ALICE_JIRA, FakeJira, JiraConnector


@pytest.fixture
def run(monkeypatch, tmp_path, capsys):
    service = FakeJira()
    monkeypatch.chdir(tmp_path)  # no .env of this machine

    def go(*argv, project="DEMO", **changed):
        values = {"AIPM_JIRA_SITE": ALICE_JIRA["site"], "AIPM_JIRA_EMAIL": ALICE_JIRA["email"],
                  "AIPM_JIRA_TOKEN": ALICE_JIRA["token"], "AIPM_JIRA_PROJECT": project, **changed}
        for name, value in values.items():
            monkeypatch.setenv(name, value)

        code = main(list(argv), connector=JiraConnector(transport=service.transport))
        out = capsys.readouterr()

        assert ALICE_JIRA["token"] not in out.out + out.err
        return code, out.out, out.err, service

    return go


def writes(service):
    return [request for request in service.requests if request.method == "POST" and "/search/" not in request.url.path]


def test_the_read_checks_change_nothing(run):
    code, out, _, service = run()

    assert code == 0, out
    assert "signed in as Alice Student" in out
    assert "project DEMO is one of them" in out and "FAIL" not in out
    assert "nothing in Jira was changed" in out
    assert writes(service) == []


def test_with_write_one_issue_is_created_and_moved(run):
    code, out, _, service = run("--write")

    assert code == 0, out
    assert "Created 1 issue in Jira project DEMO: DEMO-" in out
    assert "to In Progress" in out
    assert len(service.issues["alice-team.atlassian.net"]) == 1


def test_a_status_the_board_does_not_have_is_reported_and_the_issue_named(run):
    code, out, _, _ = run("--write", "--status", "Shipped To Mars")

    assert code == 1
    assert "FAIL  move_issue: This issue cannot be moved to that status" in out
    assert "was created and not moved" in out


def test_a_project_the_account_cannot_see_fails_the_check(run):
    code, out, _, _ = run(project="NOPE")

    assert code == 1
    assert "FAIL  project NOPE is one of them" in out


def test_refused_credentials_stop_at_the_first_step(run):
    code, out, _, service = run(AIPM_JIRA_EMAIL="someone-else@school.example")

    assert code == 1
    assert "FAIL  connecting: Jira refused the credentials." in out
    assert len(service.requests) == 1


@pytest.mark.parametrize(("changed", "says"), [
    ({"AIPM_JIRA_TOKEN": ""}, "Set AIPM_JIRA_TOKEN in .env"),
    ({"AIPM_JIRA_PROJECT": ""}, "Set AIPM_JIRA_PROJECT in .env"),
    ({"AIPM_JIRA_SITE": "https://alice-team.atlassian.net.evil.com"}, "AIPM_JIRA_SITE:"),
])
def test_a_missing_or_wrong_setting_makes_no_call(run, changed, says):
    code, out, err, service = run(**changed)

    assert code == 2 and says in err
    assert service.requests == []
