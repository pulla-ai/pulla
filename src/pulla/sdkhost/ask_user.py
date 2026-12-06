"""Adapter between Claude Code's native AskUserQuestion tool and Pulla interaction cards."""

from __future__ import annotations

from typing import Any

ASK_USER_QUESTION_TOOL_NAME = "AskUserQuestion"
MAX_ANSWER_CHARS = 2000


def ask_questions(tool_input: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate and return the structured question list or raise ValueError."""
    questions = tool_input.get("questions")
    if not isinstance(questions, list) or not 1 <= len(questions) <= 4:
        raise ValueError("AskUserQuestion requires 1-4 questions")
    seen: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for question in questions:
        if not isinstance(question, dict):
            raise ValueError("Each AskUserQuestion item must be an object")
        text = question.get("question")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Each AskUserQuestion item needs non-empty question text")
        if text in seen:
            raise ValueError("AskUserQuestion question texts must be unique")
        seen.add(text)
        options = question.get("options")
        if not isinstance(options, list) or not 2 <= len(options) <= 4:
            raise ValueError("Each AskUserQuestion item requires 2-4 options")
        opts = []
        labels = []
        for option in options:
            if not isinstance(option, dict) or not isinstance(option.get("label"), str) or not option["label"].strip():
                raise ValueError("Each AskUserQuestion option needs a non-empty label")
            label = option["label"].strip()
            labels.append(label)
            opts.append(
                {
                    "label": label,
                    "description": str(option.get("description") or "").strip(),
                }
            )
        if len(set(labels)) != len(labels):
            raise ValueError("AskUserQuestion option labels must be unique within a question")
        cleaned.append(
            {
                "question": text.strip(),
                "header": str(question.get("header") or "").strip(),
                "multiSelect": bool(question.get("multiSelect")),
                "options": opts,
            }
        )
    return cleaned


def ask_title(questions: list[dict[str, Any]]) -> str:
    first = questions[0]
    title = str(first.get("header") or first.get("question") or "需要你的选择").strip()
    if len(questions) > 1:
        title = f"{title}（共 {len(questions)} 个问题）"
    return title[:500]


def _answer_values(raw: Any) -> list[str]:
    if isinstance(raw, str):
        values = [raw]
    elif isinstance(raw, list):
        values = [item for item in raw if isinstance(item, str)]
    else:
        values = []
    return [value.strip()[:MAX_ANSWER_CHARS] for value in values if value.strip()]


def ask_answers(tool_input: dict[str, Any], values: dict[str, Any]) -> dict[str, str]:
    """Map submitted answers ({answers: {q: str | [str]}} or flat {q: ...}) to CLI answers map."""
    questions = ask_questions(tool_input)
    native = values.get("answers") if isinstance(values.get("answers"), dict) else values
    if not isinstance(native, dict):
        return {}
    answers: dict[str, str] = {}
    for index, question in enumerate(questions):
        text = question["question"]
        raw = native.get(text)
        if raw is None:
            raw = native.get(f"q{index}")
        parts = _answer_values(raw)
        other = native.get(f"{text}__other") or native.get(f"q{index}_other")
        parts.extend(_answer_values(other))
        if parts:
            answers[text] = ", ".join(dict.fromkeys(parts))[:MAX_ANSWER_CHARS]
    return answers


def ask_updated_input(tool_input: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """Build the strict updatedInput carrying the user's answers back into the SDK."""
    updated: dict[str, Any] = {
        "questions": tool_input["questions"],
        "answers": ask_answers(tool_input, values),
    }
    for key in ("annotations", "metadata"):
        if isinstance(tool_input.get(key), dict):
            updated[key] = tool_input[key]
    return updated
