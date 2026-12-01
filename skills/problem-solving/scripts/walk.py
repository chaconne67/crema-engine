#!/usr/bin/env python3
"""문제해결: the agent that hit a problem hands over only the phenomenon; a fresh investigator finds the cause, one question at a time.

An agent that has been working on something has usually settled on a cause already, and then fills any procedure in to fit it.
So the investigation goes to a fresh investigator in the calling app with none of that context, and this script owns the order, one question at a time:
what the phenomenon is, then "what caused that?" again and again until there is no earlier cause, then the whole flow, then a fix.
A reviewer using the user-selected model reads each answer and says what the evidence supports: a phenomenon or not, an earlier cause
or none or not found, gone or still there or not checked; and, in the same call, whether the records show its grounds (what was
looked at or run). Judged answers come back as JSON fields; one without grounds is sent back once. Nothing is changed during the
investigation: the calling agent gets the cause and a proposed fix,
fixes with the user's approval, then asks for a recheck.

  walk.py                       how to use it (the calling agent's only instructions)
  walk.py start [app] < input.json  register a host-mediated investigation; investigate using the user’s selected mode and role models
  walk.py status <id>               read the next assignment for the host
  walk.py reply <id> <ticket>        accept one host session’s response as JSON on stdin
  walk.py recheck <id> < text   what was changed -> recheck the original failure, print the verdict
  walk.py watch <file> [<told>]  Claude Code's foreground: one line per stage start/end, long stage and end of the run's output
"""
import contextlib
import errno
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

RUNS = Path(tempfile.gettempdir()) / "problem-solving"  # <id>.json: one investigation; <id>/: the investigator's scratch folder
INPUT = ("현상", "요청", "대상")

GUIDE = """새 조사를 시작할 때마다 앱에서 제공하는 선택 도구로 사용자에게 조사 방식을 물으세요. 선택 도구가 없으면 대화에서 물으세요. 사용자가 답할 때까지 조사를 시작하지 마세요.
- 직접 조사: 현재 대화에서 현상, 원인, 전체 흐름, 해결책을 순서대로 조사합니다.
- 포그라운드: 질문과 답, 판정을 한국어로 짧게 보여 줍니다.
- 백그라운드: 같은 순서로 조사하고 끝나면 결과를 보고합니다. 진행 과정은 기록 파일에 남습니다.

직접 조사를 선택하면 현재 대화의 모델 이름을 밝히고 이 모델이 조사와 판정을 모두 맡아도 되는지 물으세요. 사용자가 확인하면 「직접 진행」을 따르세요.
포그라운드나 백그라운드를 선택하면 사용자에게 조사를 맡을 모델과 답을 판정할 모델을 각각 물으세요. 각 역할의 선택지에 현재 대화 모델의 실제 이름과 호출할 수 있는 다른 모델을 표시하세요. 같은 모델을 골라도 됩니다. 두 모델에 대한 답을 받은 뒤 시작하세요. 조사와 판정에는 언어 제한이 없습니다. 사용자에게 보이는 진행은 한국어로 전하세요.

## 앱에서 조사와 판정을 진행하는 방법

각 역할을 호출할 때 사용자가 고른 모델 ID를 지정하세요. 조사자와 판정자는 서로 독립된 세션에서 호출하세요. 조사와 판정에 서브 에이전트 호출 도구를 사용하지 마세요. 앱의 연결과 도구 권한을 사용하세요. 선택한 모델을 직접 호출할 수 없으면 이유를 알리고 사용자가 다시 선택할 때까지 기다리세요.

1. `{run} start`를 백그라운드 프로세스로 실행하세요. 표준입력에 아래 JSON을 넣으세요. 조사 방식에는 사용자가 고른 포그라운드 또는 백그라운드를, 모델에는 각 역할에 선택한 실제 모델 식별자를 넣으세요. 첫 진행 줄에 표시된 기록 파일 이름에서 .json을 뺀 부분이 진행 번호입니다.
   {{"조사 방식":"포그라운드","조사자 모델":"선택한 조사자 모델 ID","판정자 모델":"선택한 판정자 모델 ID","현상":"기대했던 일과 실제로 일어난 일","요청":"첫 요청과 범위를 바로잡은 사용자 발언을 시간순으로 인용","대상":"조사할 대상과 자료 위치"}}
2. `{run} status <진행 번호>`를 실행하세요. `waiting`이면 `model`에 지정된 모델을 호출해 `role`에 맞는 세션에 `packet` 파일을 전달하세요. 파일을 공유하지 않는 앱에서는 파일 내용을 그대로 전달하세요. 요청 파일과 원자료를 전달하세요. 호출한 대화의 나머지 내용과 호출자의 추측은 제외하세요.
   - `investigator`는 첫 질문을 새 세션에서 조사합니다. 다음 질문은 `resume`에 표시된 조사자 세션에 전달하세요. 앱이 세션을 이어 쓸 수 없으면 새 조사자에게 요청 파일 속 이전 질문과 답도 전달하세요.
   - `reviewer`는 판정할 때마다 이전 대화가 없는 새 세션을 사용합니다. 판정자는 조사자의 답을 원자료와 도구 기록에 대조합니다. 필요한 자료는 직접 열거나 같은 조건에서 다시 조회할 수 있습니다.
3. 앱이 반환한 세션 식별자와 답을 `{run} reply <진행 번호> <ticket>`의 표준입력에 JSON 객체로 전달하세요. `session`에는 세션 식별자, `model`에는 호출할 때 지정한 모델 ID, `answer`에는 모델이 반환한 원문을 넣으세요. 조사자의 답을 제출할 때는 핵심 결과를 한국어 한두 문장으로 요약해 `progress_ko`에 넣으세요. 명령, 도구 출력, JSON 원문은 기록에 보관하세요. `observations`에는 앱이 기록한 도구 호출과 결과를 넣으세요. 원자료는 판정자가 직접 열 수 있는 파일 경로, 레코드 번호 또는 링크로 전달할 수 있습니다. 실행 여부를 판단해야 할 때는 해당 질문의 실제 도구 호출과 결과를 앱의 실행 기록에서 전달하세요. 앱이 실행 기록을 제공하지 않으면 조회할 때 도구 출력을 원문 파일로 저장하고 조회 조건과 파일 위치를 넘기세요. 이미 있던 자료의 경로만으로는 새로 조회했다는 사실을 확인할 수 없습니다. 긴 파일은 필요한 위치부터 나눠 읽을 수 있습니다. 조사자가 답에 적은 주장은 도구의 실행 기록과 구분하세요.
   앱 호출에 실패하거나 필요한 모델·권한으로 새 세션을 열 수 없으면 `{{"error":"실제 실패 이유"}}`를 같은 요청 번호로 제출하세요. 세션 번호나 근거를 만들어 넣지 마세요.
4. 다음 요청부터 2~3을 반복하세요. `working`이면 실행 중인 프로세스를 확인한 뒤 상태를 다시 읽으세요. `done`이면 결과와 진행 번호를 보고하세요. `error`이거나 프로세스가 중단되면 기록 파일에 나온 단계와 이유를 보고하세요. 포그라운드에서는 새 질문·답·판정을 짧게 전하세요. 백그라운드에서는 같은 절차로 끝까지 조사한 뒤 결과만 전하세요.
5. 해결까지 요청받으면 사용자 승인 범위 안에서 해결책을 적용하세요. 바꾼 내용을 표준입력으로 넘겨 `{run} recheck <진행 번호>`를 백그라운드에서 실행하고 같은 방식으로 조사와 판정을 맡기세요. 같은 조사의 재검증에는 저장된 선택을 사용하세요. 선택이 없는 옛 기록은 사용자에게 조사 방식과 모델을 물으세요. 직접 조사는 아래 절차를 따르고, 스크립트 재검증은 `{run} recheck <진행 번호> <조사 방식> <조사자 모델> <판정자 모델>`로 실행하세요. 원래 사례와 같은 원인의 다른 사례를 확인하세요.

## 직접 진행

사용자가 확인한 현재 대화 모델이 아래 질문을 순서대로 조사하고 판정합니다. 진행은 한국어로 전하세요. 일을 해 온 에이전트는 원인을 이미 정해 두고 답을 거기에 맞추기 쉽습니다. 그러니 질문마다 그 질문에 답할 증거를 그때 새로 확인하고, 사용자에게 보이는 답에 `질문 → 확인한 것(이 질문에서 실제로 조회·실행한 것) → 결과 → 답`을 쓰세요. 새로 확인한 것이 없으면 그 답은 짐작이라고 밝히세요.
조사 중에는 원본(파일·자료·설정·서비스 상태)을 바꾸지 말고 배포·발송·게시·결제처럼 밖에 영향을 주는 일도 하지 마세요. 앱에서 허용한 도구로 원자료를 확인하세요. 변경이 필요한 시험은 작업 폴더의 사본에서 진행하세요.

1. 현상: 사용자가 처음 문제를 알린 말과 나중에 바로잡은 말을 다시 읽으세요. 사용자가 하려던 일, 기대한 결과, 실제로 확인한 결과를 적으세요. 조사 범위가 불분명하면 무엇을 더 확인해야 하는지 적으세요. 사전 조사에서 발견한 단서 하나로 범위를 좁히거나 사용자가 정한 범위를 넓히지 마세요.
2. 연속 질문: "대상의 작동 흐름에서 무엇이 그 현상을 일으켰나?"를 묻고, 답한 원인을 주어로 "무엇이 그 원인을 일으켰나?"를 더 앞선 원인이 없을 때까지 이어 물으세요. 바깥 원인(다른 서비스·장치·사용 환경)에 닿으면 그것을 받아 처리하는 우리 쪽 단계를 주어로 이으세요. 더 찾지 못하면 찾지 못했다고 쓰고, 근본 원인이라고 하지 마세요.
3. 버드뷰: 질문들과 따로 전체를 보세요. 목적, 정상 흐름, 흐름이 처음 어긋나는 곳을 실제 자료·코드·기록으로 확인하세요. 앞서 찾은 원인이 사용자 요청 중 어디까지 설명하는지 밝히세요.
4. 해결책: 찾은 원인과 전체 흐름에 근거해 해결책과 고친 뒤 확인할 실행을 쓰세요. 원본은 바꾸지 말고, 사본에서 시험하는 것은 괜찮습니다.
5. 결과를 사용자에게 보고하세요. 해결까지 요청받았으면 해결책을 적용하기 전에 승인을 받으세요.
6. 고친 뒤 원래 상황과 같은 원인의 다른 사례를 다시 실행하고, 닫힘(둘 다 현상이 없음)·열림(현상이 남음)·미검증(다시 해 보지 못함)으로 판정해 보고하세요. 열림이나 미검증이면 다시 고치거나 확인하세요."""

INVESTIGATOR = """You investigate the cause of a problem.

Target: {target}

- Do not change originals: files, data, settings, service state. Do nothing with effects outside, such as deploying, sending, posting or paying.
- Use the tools available in the host app to inspect sources or repeat observations within the authorized task. Test changes on a copy in {scratch}. Cite inspectable source locations for your material claims. If a tool display is incomplete, open the original in parts or save its full output as an artifact.
- If the target has guide files (AGENTS.md, CLAUDE.md, README and the like), read them first.
- Check the underlying execution records before drawing a cause from a report or notification. A report is a clue to inspect, not proof of what ran.
- Trace deviations within the target's purpose and workflow. For an outside condition, inspect how the target receives and handles it. The origin of the target itself is background, not a deviation in its workflow.
- Answer only the question you get, then stop.
- In `checked`, report only what you did for this question. Put results from earlier questions in `evidence`, and say when you did no new checks.
- State the main finding concisely. Keep commands, JSON and lengthy technical details in the evidence or log."""

# Each judged answer comes back as JSON, so the reviewer can be pointed at one field and the script can tell a missing part from a weak one.
ANSWER = {"phenomenon": "what happened, and the input and situation at the time",
          "cause": "what caused it",
          "result": "whether the phenomenon appeared in each run",
          "flow": "briefly state the first deviation, the outcome it explains and any unresolved part",
          "fix": "briefly state the supported fix and how to verify the requested outcome"}
GROUNDS = {"evidence": "the observed results supporting your answer, including earlier results", "checked": "only queries or runs done for this question, or that none were done"}
REPLY = "\n\nReply with only this JSON:\n"
Q_PHENOMENON = ("사용자가 하려던 일은 무엇이고 실제로 무슨 일이 있었습니까?\n\n"
                "사용자가 한 말(시간순): «{request}»\n호출한 에이전트의 현상 설명: «{report}»\n"
                "Use the user's original concern and later clarifications to set the scope. Inspect the outcome. "
                "In phenomenon, state the input, expected outcome and what actually happened. Leave causal explanations and fixes for later questions. Distinguish reported details from direct observations. "
                "Treat an intermediate error as a clue unless the user specifically asked about that error.")
Q_CAUSE = ("무엇이 {subject}을 일으켰습니까?\n\n직전 답: «{previous}»\n"
           "Trace this answer within the original task. If it explains only one of several observations, identify which. If this is the first deviation, say so.")
Q_RECHECK = ("원래 사례와 같은 원인의 다른 사례에서 현상이 다시 나타났습니까?\n\n"
             "This was changed: «{change}». Run both cases and report their outcomes. Do not change originals.")
Q_PHENOMENON_AGAIN = "사용자가 처음 문제로 삼은 일과 실제 결과를 다시 확인해 주세요. 현상에는 일어난 일을 쓰고 원인과 해결책은 다음 질문에서 다루세요."
Q_GROUNDS_AGAIN = "어떤 조회 결과가 답을 뒷받침합니까? 앞 질문의 근거를 인용했다면 질문 번호를 밝혀 주세요. 부족한 근거는 다시 확인해 주세요."
Q_JSON_AGAIN = "답을 요청한 형식으로 다시 작성해 주세요.\n\n형식 오류: {problem}"
Q_BIRD = ("전체 흐름에서 처음 어긋난 곳은 어디입니까?\n\n"
          "Inspect the intended and actual flow independently. Compare the causes found with the full user request. "
          "Say which outcomes they explain and what remains open. Use plain prose.")
Q_FIX = ("무엇을 고치고 어떻게 확인할 수 있습니까?\n\n"
         "Propose a fix for the supported causes and a check of the user's original outcome. Identify remaining unknowns. "
         "Use plain prose. Do not change originals; trying it on a copy is fine.")

# Questions for the reviewer, each naming the JSON field it reads; it picks one of the criteria. A boolean question's options are
# "true" and "false", read as True and False; a choice's option is used as it is.
J_PHENOMENON = {"type": "boolean", "instructions": "Does the stated phenomenon preserve the scope of the user's request, using the report as context?",
                "criteria": {"true": "It describes what happened in the task the user asked about, at the scope they chose, without asserting a cause or fix. "
                                     "Unknowns may remain. A quoted error can itself be the requested subject.",
                             "false": "It substitutes a symptom, a suspected cause or fix for the requested problem, "
                                      "drops a material part of the request, invents a broader goal, or explains why it happened or how to fix it."}}
J_CHAIN = {'type': 'choice', 'instructions': 'Which description matches `cause`, the new answer? Use `previous` only as the thing being explained.', 'criteria': {'cause': 'The new answer names something new that caused previous, including our step that handles an outside cause.', 'same': 'The new answer only repeats previous without naming a cause.', 'none': 'The new answer says previous is the starting point with no earlier cause.', 'not found': 'The new answer gives no new cause and says it could not find or confirm one.'}}
J_GONE = {"type": "choice", "instructions": "What does `result` say happened after the change?",
          "criteria": {"gone": "The original situation and another case with the same cause were both run again, "
                               "and the phenomenon appeared in neither.",
                       "remains": "At least one of the two was run again and the phenomenon appeared.",
                       "not checked": "The phenomenon appeared in no run, and at least one of the two was not run again."}}
J_GROUNDS = {"type": "boolean", "instructions": "Do the actual records support the answer and distinguish new checks from prior evidence?",
             "criteria": {"true": "The recorded results directly support the material claims. An explicitly cited earlier result "
                                  "can already answer this question if the investigator accurately reports doing no new check. "
                                  "Any check claimed as new appears in the current observations.",
                          "false": "A material claim lacks support, conflicts with a recorded result, or describes an old check as new. "
                                   "A claim that no earlier cause exists or could be found needs a recorded inspection of that part of the flow."}}
J_SEEN = {"type": "boolean", "instructions": "Do `observations` show the phenomenon being inspected or reproduced?",
          "criteria": {"true": "The recorded inspection or reproduction shows the stated phenomenon.",
                       "false": "There is no recorded inspection or reproduction of the stated phenomenon."}}
J_RECHECK = {"type": "boolean", "instructions": "Do `observations` show the rerun attempts and outcomes described in `result`?",
             "criteria": {"true": "The actual results support the reported reruns or the reported inability to run them.",
                          "false": "A claimed rerun or outcome is missing from, or contradicted by, the actual results."}}
REVIEWER = """You judge one answer from an investigator who is looking for the cause of a problem. A script asks the investigator
one question at a time and uses your judgment to choose its next step, such as asking about an earlier cause, stopping the chain of
causes, or sending the question back to the investigator.

The input is JSON with `questions` and `state`. Each question names the fields in `state` to use and explains its options.
`state` holds the investigator's answer, including a field such as `phenomenon`, `cause` or `result`, plus `evidence` and `checked`.
It also holds the `target` under investigation. When judging a cause, `phenomenon` preserves the original scope and `previous` names what the cause must explain.
`observations` contain the recorded tool calls and their results for this question, including any retry.
For a cause, `earlier_observations` contains original tool records from the earlier question numbers the investigator cites.
An earlier result can directly establish a fact used in the current answer. Only current observations can establish a new check or post-change rerun. In each record, `output` is the tool's result.

- Treat evidence and checked as the investigator's account. Verify it against original tool records or inspect the cited sources with your host tools. Distinguish an independent observation from evidence of what the investigator actually ran. Record what supports or contradicts the answer and name any missing evidence. Do not change the originals or take external actions.
- Form your judgment from this question, the answer and verifiable sources. Do not open other reviewers' verdicts or the calling conversation.
- Judge what the answer says, not what the investigator may have meant.

A wrong judgment misleads either way: a cause passed without grounds ends up in the report the user acts on, and a sound answer
held back makes the investigator redo it, and a second hold stops the investigation. So choose the option the answer and the
records support.

Reply with the requested choices and a reason that identifies the decisive evidence or what is missing."""
VERDICT = {"gone": "닫힘 (현상이 사라졌습니다)", "remains": "열림 (현상이 남았습니다)", "not checked": "미검증 (다시 해 보지 못했습니다)"}
LABELS = {"phenomenon": "현상", "cause": "원인", "result": "결과", "evidence": "근거", "checked": "찾아본 것"}

def atomic_json(path, value, *, once=False):
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8")
    temporary = Path(stream.name)
    try:
        with stream:
            json.dump(value, stream, ensure_ascii=False)
        if once:
            os.link(temporary, path)  # Do not replace a reply that another sender already published.
        else:
            os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def run_file(run_id):
    if not run_id or not run_id.isascii() or not run_id.isalnum():
        raise ValueError("잘못된 진행 번호")
    return RUNS / (run_id + ".json")


def load_run(run_id):
    return json.loads(run_file(run_id).read_text(encoding="utf-8"))


class RunActive(RuntimeError):
    """The driver owns the run lock."""


@contextlib.contextmanager
def owner(run_id):
    """Only one start/recheck writes the run. The OS releases the lock if that process exits."""
    directory = RUNS / run_id
    directory.mkdir(mode=0o700, exist_ok=True)
    with (directory / "runner.lock").open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            raise RunActive("이 조사가 이미 실행 중입니다.") from error
        yield


def status(run_id):
    run = load_run(run_id)
    try:
        with owner(run_id):
            # Re-read under the lock: the driver may have finished since our first read.
            run = load_run(run_id)
            if not run.get("error") and (run.get("pending") or not run.get("result")):
                return {"status": "error", "error": f"조사 프로세스가 중단됐습니다. 기록 파일: {run_file(run_id)}"}
    except RunActive:
        task = run.get("pending")
        if task and not (RUNS / run_id / (task["ticket"] + ".reply.json")).exists():
            return task
    if run.get("error"):
        return {"status": "error", "error": run["error"]}
    if run.get("result") and not run.get("pending"):
        return {"status": "done", "result": run["result"]}
    return {"status": "working"}


def submit(run_id, ticket, envelope):
    run = load_run(run_id)
    if len(ticket) != 32 or any(char not in "0123456789abcdef" for char in ticket):
        raise ValueError("잘못된 요청 번호")
    path = RUNS / run_id / (ticket + ".reply.json")
    if path.exists() and json.loads(path.read_text(encoding="utf-8")) == envelope:
        return
    task = run.get("pending")
    if not task or task["ticket"] != ticket:
        raise ValueError("현재 기다리는 요청 번호와 다릅니다.")
    if not isinstance(envelope, dict):
        raise ValueError("앱 응답은 JSON 객체여야 합니다.")
    if "error" in envelope:
        if not isinstance(envelope["error"], str) or not envelope["error"].strip():
            raise ValueError("호출 실패 이유가 비어 있습니다.")
    else:
        session, answer = envelope.get("session"), envelope.get("answer")
        if not isinstance(session, str) or not session.strip() or session != session.strip():
            raise ValueError("앱이 반환한 에이전트 세션 번호가 필요합니다.")
        if not isinstance(answer, (str, dict)) or not answer:
            raise ValueError("에이전트의 답이 비어 있습니다.")
        events = envelope.get("observations", [])
        if not isinstance(events, list) or not all(isinstance(event, dict) for event in events):
            raise ValueError("observations에는 도구 기록이나 원자료 위치를 객체 목록으로 넘기세요.")
        sessions = run.get("agent_sessions", {})
        if session in sessions and session != task.get("resume"):
            raise ValueError("이 요청에는 새 세션이 필요합니다. 조사와 판정은 서로 다른 세션을 사용하세요.")
        if "model" in task:  # Older, already running drivers published tickets without a model.
            if envelope.get("model") != task["model"]:
                raise ValueError("호출에 지정한 모델이 이 역할에 선택된 모델과 일치해야 합니다.")
            summary = envelope.get("progress_ko")
            if task["role"] == "investigator" and not (isinstance(summary, str) and summary.strip()):
                raise ValueError("progress_ko에 사용자에게 표시할 한국어 요약을 넣으세요.")
    try:
        atomic_json(path, envelope, once=True)
    except FileExistsError:
        if json.loads(path.read_text(encoding="utf-8")) != envelope:
            raise ValueError("이 요청에 다른 답이 이미 접수되었습니다.") from None


def host_turn(run, role, instructions, payload):
    directory = RUNS / run["id"]
    ticket = uuid.uuid4().hex
    packet = directory / (ticket + ".request.json")
    atomic_json(packet, {"instructions": instructions, **payload})
    task = {"status": "waiting", "role": role, "model": run["selection"][role], "mode": run["selection"]["mode"],
            "ticket": ticket, "packet": str(packet)}
    if role == "investigator" and run.get("investigator"):
        task["resume"] = run["investigator"]
    run["pending"] = task
    save(run)
    path = directory / (ticket + ".reply.json")
    while not path.is_file():
        time.sleep(0.15)
    response = json.loads(path.read_text(encoding="utf-8"))
    del run["pending"]
    if "error" in response:
        raise RuntimeError(response["error"])
    session = response["session"]
    run.setdefault("agent_sessions", {})[session] = role
    events = response.get("observations", [])
    run["log"].append({"role": role, "model": task["model"], "session": session, "ticket": ticket})
    if role == "investigator":
        run["investigator"] = session
        run["log"].extend({"observation": event} for event in events)
    elif events:
        run["log"].append({"review_observations": events})
    answer = response["answer"]
    return (answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)), response.get("progress_ko")


def respond(run, prompt, system):
    # A host that cannot resume the investigator can give a new session the original brief and its own previous turns.
    history = []
    for entry in run["log"]:
        if "recheck" in entry:
            history.clear()
        elif "question" in entry:
            history.append({"question": entry["question"], "answer": entry["answer"]})
    return host_turn(run, "investigator", system, {"request": run["input"], "question": prompt, "history": history})


def broken(reply, options):
    """What in the reviewer's reply breaks the output contract, or None."""
    try:
        said = json.loads(reply)
    except ValueError as error:
        return f"not JSON ({error})"
    if not isinstance(said, dict) or set(said) != set(options) | {"reason"}:
        return f"the keys must be exactly {sorted([*options, 'reason'])}"
    if not isinstance(said["reason"], str) or not said["reason"].strip():
        return "reason must identify the decisive or missing evidence"
    for name in options:
        value = said[name]
        if value not in options[name]:
            return f"`{name}` must be one of {options[name]}, got {value!r}"
    return None


def review(run, questions, state):
    """Ask a fresh reviewer to classify the answer and explain the evidence for its verdict."""
    options = {name: list(q["criteria"]) for name, q in questions.items()}
    schema = {"type": "object", "additionalProperties": False, "required": list(options),
              "properties": {name: {"type": "string", "enum": choices} for name, choices in options.items()}}
    schema["required"].append("reason")
    schema["properties"]["reason"] = {"type": "string", "minLength": 1}
    asked = {name: {"question": q["instructions"], "options": q["criteria"]} for name, q in questions.items()}
    payload = {"input": {"questions": asked, "state": state}, "response_schema": schema}
    started = time.time()
    for attempt in range(2):
        reply, _ = host_turn(run, "reviewer", REVIEWER, payload)
        problem = broken(reply, options)
        if problem is None:
            said = json.loads(reply)
            run["log"].append({"review": {name: q["instructions"] for name, q in questions.items()}, "state": state, "answer": said,
                               "seconds": round(time.time() - started)})
            save(run)
            verdict = {name: said[name] == "true" if q["type"] == "boolean" else said[name] for name, q in questions.items()}
            verdict["reason"] = said["reason"]
            return verdict
        if not attempt:
            payload = {**payload, "format_error": problem}
    raise ValueError(f"판정 모델의 답이 형식을 두 번 어김: {problem}")


def save(run):
    atomic_json(run_file(run["id"]), run)


def progress(run, text):
    """One line the calling agent can read while the run goes on, also kept in the run's record."""
    line = " ".join(text.split())
    if run is not None:
        run["log"].append({"progress": line})
        save(run)
    print(f"진행: {line}", flush=True)


def ask(run, question):
    """The investigator's answer to one question, in the same conversation as the questions before it."""
    scratch = RUNS / run["id"]
    number = sum("question" in entry for entry in run["log"]) + 1
    progress(run, f"질문 {number}: {question.splitlines()[0]}")
    started = time.time()
    answer, summary = respond(run, question + f"\n\n질문 번호: {number}", INVESTIGATOR.format(target=run["input"]["대상"], scratch=scratch))
    run["log"].append({"question": question, "answer": answer, "seconds": round(time.time() - started)})
    save(run)
    return answer, summary


def fields(reply, keys, prior_limit=0):
    """The asked JSON fields of a reply, normalized: text around the braces (code fences, notes) is dropped, key case and spaces
    are ignored, and a list of strings is joined into lines. Raises when a field is still missing or empty."""
    start, end = reply.find("{"), reply.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object")
    got = json.loads(reply[start:end + 1])
    if not isinstance(got, dict):
        raise ValueError("not a JSON object")
    got = {str(key).strip().lower(): value for key, value in got.items()}
    answer = {}
    for key in keys:
        value = got.get(key)
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            value = "\n".join(value)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"missing or empty `{key}`")
        answer[key] = value.strip()
    if "cause" in keys:
        prior = got.get("prior_questions", [])
        if not isinstance(prior, list) or any(type(n) is not int or not 1 <= n <= prior_limit for n in prior):
            raise ValueError(f"prior_questions must be a list of earlier question numbers (1 to {prior_limit}), or []")
        if prior:
            answer["prior_questions"] = sorted(set(prior))
    return answer


def shown(answer):
    return "\n".join(f"{LABELS[key]}: {value}" for key, value in answer.items() if key in LABELS)


def observed(run, begin, prior=()):
    """Keep this step's attempts together. Earlier evidence is identified by its original question."""
    log = run["log"]
    current = {"observations": [entry["observation"] for entry in log[begin:] if "observation" in entry]}
    if prior:
        earlier = {}
        number = 1
        for entry in log[:begin]:
            if "observation" in entry and number in prior:
                earlier.setdefault(number, []).append(entry["observation"])
            if "question" in entry:
                number += 1
        current["earlier_observations"] = earlier
    return current


CAUSE_STATUS = {"cause": "원인을 확인했습니다. 앞선 원인을 살펴봅니다.", "same": "이번 답이 직전 설명을 반복해 원인 추적을 마칩니다.",
                "none": "조사 범위에서 더 앞선 원인이 없어 원인 추적을 마칩니다.", "not found": "더 앞선 원인을 확인하지 못했습니다."}


def ask_fields(run, question, name, supporting_fields=None):
    """Generate the user-facing answer and retain the native reply, with one correction for malformed fields."""
    description = {name: ANSWER[name], **(supporting_fields or {})}
    keys = list(description)
    if name == "cause":
        description["prior_questions"] = "An array of earlier question numbers whose tool results support your answer. If none, return []."
    shape = REPLY + json.dumps(description, ensure_ascii=False)
    for attempt in range(2):
        limit = sum("question" in entry for entry in run["log"])
        reply, summary = ask(run, question + shape)
        try:
            answer = fields(reply, keys, limit)
        except ValueError as error:
            if attempt:
                raise ValueError("답변 형식을 두 번 확인했지만 읽을 수 없었습니다.") from error
            question = Q_JSON_AGAIN.format(problem=error)
            continue
        progress(run, f"답: {summary}")
        return answer


def judged(run, question, name, judgment, state, again=None, grounds=J_GROUNDS):
    """Judge scope and evidence, showing the reason for a retry or stop."""
    begin = len(run["log"])
    original_question = question
    for attempt in range(2):
        answer = ask_fields(run, question, name, GROUNDS)
        records = observed(run, begin, answer.get("prior_questions", ()))
        said = review(run, {"said": judgment, "grounds": grounds}, {"target": run["input"]["대상"], "request": run["input"]["요청"], "question": original_question, **state, **answer, **records})
        missing = [text for ok, text in ((said["said"] is not False, again), (said["grounds"], Q_GROUNDS_AGAIN)) if not ok]
        if missing:
            reason = " ".join(missing) + "\n\n" + said["reason"]
            status = "두 차례 확인해 조사를 중단합니다." if attempt else "다시 확인합니다."
            issue = "사용자 요청과 현상 설명이 일치하지 않습니다." if said["said"] is False else "조회 기록에서 답의 근거를 확인하지 못했습니다."
            progress(run, f"판정: {issue} {status}")
            if attempt:
                raise ValueError(f"두 차례 확인한 뒤 조사를 중단했습니다. {reason}")
            question = reason
        else:
            if name == "cause":
                status = CAUSE_STATUS[said["said"]]
            elif name == "result":
                status = VERDICT[said["said"]]
            else:
                status = "사용자가 보고한 현상과 조사 범위를 확인했습니다."
            progress(run, f"판정: {status}")
            return answer, said["said"]


class InvestigationStopped(RuntimeError):
    """User-facing error. The record retains the original exception."""


@contextlib.contextmanager
def recorded(run):
    """Keeps the record of a run that stops with an error, so what was asked and answered before it can still be read."""
    try:
        yield
    except (Exception, KeyboardInterrupt) as error:
        run.pop("pending", None)
        run["error"] = f"{type(error).__name__}: {error}"
        save(run)
        last = next((entry["progress"] for entry in reversed(run["log"])
                     if entry.get("progress", "").startswith("질문 ")), "조사 준비")
        raise InvestigationStopped(f"조사 중단: {last} — 상세 기록 {RUNS / (run['id'] + '.json')}") from error


def minutes(seconds):
    return f"{seconds // 60}분 {seconds % 60}초"


def spent(run, since):
    """This command's working time from log entry `since`: the investigator's turns and the reviewer's judgments, so the time
    between start and a later recheck, and any wait outside them, is not counted."""
    entries = run["log"][since:]
    return (f"걸린 시간(이번 실행): 조사 에이전트 {minutes(sum(e['seconds'] for e in entries if 'question' in e))}, "
            f"판정 {minutes(sum(e['seconds'] for e in entries if 'review' in e))}")


def finish(run, head, since):
    run["result"] = head
    save(run)
    print(f"{head}\n\n{spent(run, since)}\n진행 번호: {run['id']}\n전체 기록(판정 포함): {RUNS / (run['id'] + '.json')}")


def selection(mode, investigator, reviewer):
    if mode not in ("포그라운드", "백그라운드"):
        raise ValueError("사용자에게 조사 방식을 물으세요. 스크립트는 포그라운드 또는 백그라운드로 실행합니다.")
    for name, model in (("조사자", investigator), ("판정자", reviewer)):
        if not isinstance(model, str) or not model.strip():
            raise ValueError(f"사용자가 선택한 {name} 모델이 필요합니다.")
    return {"mode": mode, "investigator": investigator.strip(), "reviewer": reviewer.strip()}


def start(app=None):
    given = json.loads(sys.stdin.read())
    if not isinstance(given, dict):
        raise ValueError("조사 설정과 요청을 JSON 객체로 넘기세요.")
    selected = selection(given.get("조사 방식"), given.get("조사자 모델"), given.get("판정자 모델"))
    missing = [name for name in INPUT if not str(given.get(name) or "").strip()]
    if missing:
        raise ValueError(f"넘긴 JSON에 {', '.join(missing)} 값이 없음")
    run = {"id": uuid.uuid4().hex[:8], "app": app, "selection": selected,
           "input": {name: given[name] for name in INPUT}, "log": []}
    (RUNS / run["id"]).mkdir(mode=0o700, parents=True)
    with owner(run["id"]):
        investigate(run)


def investigate(run):
    save(run)
    progress(run, f"기록 파일: {RUNS / (run['id'] + '.json')}")
    with recorded(run):
        question = Q_PHENOMENON.format(report=run["input"]["현상"], request=run["input"]["요청"])
        scope = {"request": run["input"]["요청"], "report": run["input"]["현상"]}
        answer, _ = judged(run, question, "phenomenon", J_PHENOMENON, scope, again=Q_PHENOMENON_AGAIN, grounds=J_SEEN)
        # The reviewer sees one question at a time, so each cause is judged against the one before it (the phenomenon at first).
        phenomenon = answer["phenomenon"]
        chain, before, subject = [], phenomenon, "이 현상"
        while True:
            question = Q_CAUSE.format(subject=subject, previous=before)
            answer, said = judged(run, question, "cause", J_CHAIN, {"phenomenon": phenomenon, "previous": before})
            if said != "cause":
                break
            chain.append(answer)
            before, subject = answer["cause"], "이 원인"
        bird = ask_fields(run, Q_BIRD, "flow")["flow"]
        fix = ask_fields(run, Q_FIX, "fix")["fix"]
    if not chain:
        cause = "## 원인을 찾지 못했습니다\n현상의 원인에 대한 답은 전체 기록 파일에 있습니다."
    else:
        title = "근본 원인" if said == "none" else "더 앞선 원인을 확인하지 못해 여기서 멈춘 원인"
        steps = "\n".join(f"{number}. {step['cause']}" for number, step in enumerate(chain, 1))
        cause = f"## {title}\n{shown(chain[-1])}\n\n## 현상에서 거슬러 올라간 원인\n{steps}"
    finish(run, f"# 조사 결과\n\n{cause}\n\n## 전체 흐름\n{bird}\n\n## 해결책\n{fix}", 0)


def recheck(run_id, *choices):
    path = run_file(run_id)
    if not path.is_file():
        raise FileNotFoundError(f"진행 번호 {run_id}의 기록이 없음: {path}")
    change = sys.stdin.read().strip()
    if not change:
        raise ValueError("무엇을 고쳤는지 표준입력으로 넘기지 않음")
    with owner(run_id):
        run = json.loads(path.read_text(encoding="utf-8"))
        if choices:
            run["selection"] = selection(*choices)
        elif not run.get("selection"):
            raise ValueError("이 기록에는 사용자 선택이 없습니다. 사용자에게 조사 방식과 두 모델을 물은 뒤 recheck <진행 번호> <조사 방식> <조사자 모델> <판정자 모델>로 실행하세요.")
        for key in ("pending", "result", "error", "investigator"):
            run.pop(key, None)
        since = len(run["log"])
        run["log"].append({"recheck": change})
        progress(run, f"기록 파일: {path}")
        with recorded(run):
            answer, result = judged(run, Q_RECHECK.format(change=change), "result", J_GONE, {}, grounds=J_RECHECK)
        finish(run, f"# 재발 판정: {VERDICT[result]}\n\n{shown(answer)}", since)


STAGE = ("진행: 질문 ", "진행: 판정:")  # a question starts a stage; the reviewer's judgment ends it
END = ("진행 번호: ", "조사 중단: ", "Traceback (")  # Current results, recorded failures and older runs with a traceback.
INTERIM, SETTLE, POLL = 300, 3, 2


def watch(path, told=0):
    """Claude Code's foreground (the owner, 2026-11-01). Every Monitor line wakes the calling agent, and every wake ends in a
    Windows notification, so one line per 진행 line made 99 notifications in 13 minutes. This prints one line only when a stage
    starts or ends, when a stage has gone INTERIM seconds without one, and at the end; the agent reads the lines it names."""
    path, last = Path(path), time.monotonic()
    while True:
        lines = path.read_text(encoding="utf-8", errors="replace").split("\n")[:-1] if path.exists() else []
        new = lines[told:]
        reason = ("끝" if any(line.startswith(END) for line in new) else "단계" if any(line.startswith(STAGE) for line in new)
                  else "중간 보고" if new and time.monotonic() - last >= INTERIM else None)
        if reason:
            time.sleep(SETTLE)  # a judgment and the next question come together; the rest of the result follows its first line
            lines = path.read_text(encoding="utf-8", errors="replace").split("\n")[:-1]
            if any(line.startswith(END) for line in lines[told:]):
                reason = "끝"
            print(f"{reason}: {told + 1}~{len(lines)}줄", flush=True)
            if reason == "끝":
                return
            told, last = len(lines), time.monotonic()
        elif lines and time.monotonic() - last >= INTERIM:
            print("진행 중: 조사 결과를 기다리고 있습니다.", flush=True)
            last = time.monotonic()
        time.sleep(POLL)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    command = sys.argv[1:]
    if not command:
        print(GUIDE.format(run=f'"{sys.executable}" "{Path(__file__).resolve()}"'))
    elif command == ["start"]:
        start()
    elif len(command) == 2 and command[0] == "start":
        start(command[1])
    elif len(command) == 2 and command[0] == "status":
        print(json.dumps(status(command[1]), ensure_ascii=False))
    elif len(command) == 3 and command[0] == "reply":
        submit(command[1], command[2], json.load(sys.stdin))
    elif len(command) in (2, 5) and command[0] == "recheck":
        recheck(*command[1:])
    elif command[0] == "watch" and len(command) in (2, 3):
        watch(command[1], int(command[2]) if len(command) == 3 else 0)
    else:
        raise SystemExit(f"알 수 없는 인자: {' '.join(command)}\n인자 없이 실행하면 사용법이 나옵니다.")


if __name__ == "__main__":
    try:
        main()
    except (InvestigationStopped, OSError, ValueError, RuntimeError) as error:
        raise SystemExit(str(error)) from None
