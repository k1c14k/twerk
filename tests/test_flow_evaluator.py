import pytest
from twerk.flow_evaluator import eval_rule_condition, evaluate_logical_status


def test_eval_atomic_all():
    context = {
        "stories": [{"status": "to_do"}, {"status": "to_do"}],
        "tasks": [{"status": "done"}, {"status": "done"}],
    }
    assert eval_rule_condition("all(stories).status == 'to_do'", context) is True
    assert eval_rule_condition("all(stories).status == 'done'", context) is False
    assert eval_rule_condition("all(tasks).status == 'done'", context) is True


def test_eval_atomic_exist():
    context = {
        "bugs": [{"status": "to_do"}, {"status": "done"}],
        "feedback": [{"status": "done"}],
    }
    assert eval_rule_condition("exist(bugs).status != 'done'", context) is True
    assert eval_rule_condition("exist(feedback).status != 'done'", context) is False


def test_eval_complex_expression():
    context = {
        "tasks": [{"status": "done"}, {"status": "to_do"}],
    }
    expr = "exist(tasks).status == 'in_progress' or (exist(tasks).status == 'done' and exist(tasks).status == 'to_do')"
    assert eval_rule_condition(expr, context) is True

    context_all_done = {
        "tasks": [{"status": "done"}, {"status": "done"}],
    }
    assert eval_rule_condition(expr, context_all_done) is False


def test_evaluate_logical_status_order():
    rules = {
        "blocked": "exist(feedback).status != 'done'",
        "done": "all(tasks).status == 'done'",
        "in_progress": "exist(tasks).status == 'in_progress' or (exist(tasks).status == 'done' and exist(tasks).status == 'to_do')",
        "to_do": "otherwise",
    }

    # Case 1: feedback is not done -> blocked
    c1 = {
        "feedback": [{"status": "to_do"}],
        "tasks": [{"status": "done"}],
    }
    assert evaluate_logical_status(rules, c1) == "blocked"

    # Case 2: feedback done, all tasks done -> done
    c2 = {
        "feedback": [{"status": "done"}],
        "tasks": [{"status": "done"}, {"status": "done"}],
    }
    assert evaluate_logical_status(rules, c2) == "done"

    # Case 3: one task done, one to_do -> in_progress
    c3 = {
        "feedback": [{"status": "done"}],
        "tasks": [{"status": "done"}, {"status": "to_do"}],
    }
    assert evaluate_logical_status(rules, c3) == "in_progress"

    # Case 4: all tasks to_do -> to_do (via otherwise)
    c4 = {
        "feedback": [{"status": "done"}],
        "tasks": [{"status": "to_do"}, {"status": "to_do"}],
    }
    assert evaluate_logical_status(rules, c4) == "to_do"
