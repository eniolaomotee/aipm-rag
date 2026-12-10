"""scripts.prompt_size: the prompt is measured as it would be sent, and no
model is asked."""

import pytest

from scripts import prompt_size
from scripts.prompt_size import Recorder, Size, measure, report
from test_assistant import CHARTER_QUESTION, CONFIG, RISK_QUESTION, corpus, pipeline, read_only  # noqa: F401

QUESTIONS = [CHARTER_QUESTION, RISK_QUESTION]


def test_more_passages_make_a_larger_prompt(pipeline):  # noqa: F811
    one, two, three = measure(QUESTIONS, pipeline, ks=(1, 2, 3), config=CONFIG)

    assert (one.k, one.questions, one.passages_median) == (1, 2, 1)
    assert two.passages_median == 2 and three.passages_median == 3
    assert one.prompt_tokens_median < two.prompt_tokens_median < three.prompt_tokens_median
    assert one.prompt_tokens_median <= one.prompt_tokens_p95 <= one.prompt_tokens_max
    assert one.reply_tokens_max == CONFIG.max_output_tokens


def test_the_size_is_that_of_the_prompt_an_answer_would_send(pipeline):  # noqa: F811
    from aipm_generation.prompt import SYSTEM_PROMPT

    size = measure([CHARTER_QUESTION], pipeline, ks=(1,), config=CONFIG)[0]
    fixed = len(SYSTEM_PROMPT) / CONFIG.chars_per_token + CONFIG.prompt_overhead_tokens

    # The instructions and the overhead, and at least the question and one passage.
    assert size.prompt_tokens_max > fixed + len(CHARTER_QUESTION) / CONFIG.chars_per_token
    assert size.prompt_tokens_max < CONFIG.num_ctx


def test_the_stand_in_model_declines_and_keeps_only_sizes():
    recorder = Recorder()
    user = '<chunk id="1">\nx\n</chunk> q'
    reply = recorder.complete_json(
        [{"role": "system", "content": "abc"}, {"role": "user", "content": user}], {}, CONFIG
    )

    assert '"evidence_level": "none"' in reply
    assert recorder.sent == [(3 + len(user), 1)]


def test_a_token_limit_becomes_answers_per_minute():
    size = Size(k=5, questions=48, passages_median=5, prompt_tokens_median=3300,
                prompt_tokens_p95=3600, prompt_tokens_max=4300, reply_tokens_max=700)

    assert size.worst_case_tokens == 5000
    assert size.questions_per_minute(30000) == (7.5, 6.0)


def test_the_report_has_sizes_and_no_question(pipeline):  # noqa: F811
    sizes = measure(QUESTIONS, pipeline, ks=(1, 2), config=CONFIG)

    plain, limited = report(sizes), report(sizes, tokens_per_minute=30000)

    assert "2 questions" in plain and "answers/min" not in plain and "answers/min" in limited
    assert "must be checked with the generation evaluation" in plain
    assert "charter" not in limited.lower() and "risk" not in limited.lower()


@pytest.mark.parametrize("arguments", [["--ks", "0"], ["--ks", "a,b"], ["--tokens-per-minute", "0"]])
def test_values_that_make_no_sense_are_refused(arguments):
    with pytest.raises(SystemExit):
        prompt_size.main(arguments)
