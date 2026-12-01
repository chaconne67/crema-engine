"""Regression checks for the shared investigation and the calling app’s independent sessions."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import walk


CHOICES = {"조사 방식": "포그라운드", "조사자 모델": "model-i", "판정자 모델": "model-r"}


def reply(name, value, evidence="기록이 그렇다", checked="기록을 읽음", summary=None):
    """Native investigator answer and the host’s Korean progress summary."""
    return json.dumps({name: value, "evidence": evidence, "checked": checked}, ensure_ascii=False), summary or value


def said(value, grounds=True):
    """What the mocked reviewer says about one answer: its judgment, and whether the records show its grounds."""
    return {"said": value, "grounds": grounds, "reason": "원자료를 대조했습니다."}


class WalkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.patch = patch.object(walk, "RUNS", self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def run_state(self, app="codex"):
        run = {"id": "test", "app": app, "selection": walk.selection(*CHOICES.values()), "session": "session", "asked": False,
               "input": {"현상": "입력 후 결과가 없음", "요청": "확인", "대상": "fixture"}, "log": []}
        (self.root / run["id"]).mkdir(exist_ok=True)
        return run

    def start(self, app, answers, judgments):
        """walk.start with the investigator's answers (or an exception) and the reviewer's judgments given in order."""
        with patch.object(walk, "review", side_effect=judgments), \
                patch.object(walk, "respond", side_effect=answers) as investigator, \
                patch.object(walk.sys, "stdin", io.StringIO(json.dumps({**CHOICES, "현상": "입력 후 결과가 없음", "요청": "확인", "대상": "fixture"}))), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            walk.start(app)
        return output.getvalue(), investigator

    def test_start_needs_user_selection_before_creating_a_run(self):
        brief = {"현상": "현상", "요청": "요청", "대상": "대상"}
        for missing in CHOICES:
            settings = CHOICES.copy()
            del settings[missing]
            with self.subTest(missing=missing), patch.object(walk.sys, "stdin", io.StringIO(json.dumps({**brief, **settings}))), self.assertRaises(ValueError):
                walk.start()
        self.assertEqual(list(self.root.iterdir()), [])
        with self.assertRaisesRegex(ValueError, "스크립트"):
            walk.selection("직접 조사", "a", "a")
        self.assertEqual(walk.selection("백그라운드", "a", "a"), {"mode": "백그라운드", "investigator": "a", "reviewer": "a"})

    def test_legacy_recheck_needs_choices_before_touching_the_record(self):
        run = self.run_state()
        del run["selection"]
        run["result"] = "이전 결과"
        walk.save(run)
        with patch.object(walk.sys, "stdin", io.StringIO("원인 수정")), self.assertRaisesRegex(ValueError, "사용자 선택"):
            walk.recheck(run["id"])
        self.assertEqual(walk.load_run(run["id"]), run)
        with patch.object(walk.sys, "stdin", io.StringIO("원인 수정")), patch.object(walk, "judged", return_value=({"result": "정상"}, "gone")):
            walk.recheck(run["id"], "백그라운드", "a", "b")
        self.assertEqual(walk.load_run(run["id"])["selection"]["reviewer"], "b")

    def test_progress_shows_korean_summary_and_keeps_original_answers_and_feedback(self):
        run = self.run_state()
        native = reply("phenomenon", "Original finding", evidence="File evidence", checked="Read the file", summary="값이 비어 있습니다.")
        retry = {"said": True, "grounds": False, "reason": "Check the original record."}
        with patch.object(walk, "respond", return_value=native), patch.object(walk, "review", side_effect=[retry, said(True)]), contextlib.redirect_stdout(io.StringIO()) as out:
            answer, _ = walk.judged(run, walk.Q_PHENOMENON_AGAIN, "phenomenon", walk.J_PHENOMENON, {}, again=walk.Q_PHENOMENON_AGAIN)
        self.assertEqual(answer["phenomenon"], "Original finding")
        self.assertIn("답: 값이 비어 있습니다.", out.getvalue())
        self.assertNotIn("Original finding", out.getvalue())
        self.assertNotIn(retry["reason"], out.getvalue())
        self.assertTrue(any(retry["reason"] in e.get("question", "") for e in run["log"]))

    def test_start_and_recheck_share_the_same_workflow(self):
        answers = [reply("phenomenon", "입력 후 결과가 없음"), reply("cause", "조건 누락"), reply("cause", "앞선 원인 없음"),
                   reply("flow", "흐름 설명"), reply("fix", "조건을 반영"), reply("result", "다시 해 보니 결과가 나옴")]
        for app in ("claude", "codex", "hermes", "crema"):
            with self.subTest(app=app), patch.object(walk, "review", side_effect=[said(True), said("cause"), said("none"), said("gone")]), \
                    patch.object(walk, "respond", side_effect=answers) as investigator, \
                        contextlib.redirect_stdout(io.StringIO()) as output:
                with patch.object(walk.sys, "stdin", io.StringIO(json.dumps({**CHOICES, "현상": "입력 후 결과가 없음", "요청": "확인", "대상": "fixture"}))):
                    walk.start(app)
                run = json.loads(next(p for p in self.root.glob("*.json") if json.loads(p.read_text(encoding="utf-8"))["app"] == app).read_text(encoding="utf-8"))
                with patch.object(walk.sys, "stdin", io.StringIO("조건 반영")):
                    walk.recheck(run["id"])
                saved = json.loads((self.root / (run["id"] + ".json")).read_text(encoding="utf-8"))
                self.assertEqual(saved["app"], app)
                self.assertIn("## 근본 원인\n원인: 조건 누락\n근거: 기록이 그렇다\n찾아본 것: 기록을 읽음", output.getvalue())
                self.assertIn("재발 판정: 닫힘", output.getvalue())
                self.assertIn(f"진행: 기록 파일: {self.root / (run['id'] + '.json')}", output.getvalue())
                self.assertIn("진행: 질문 2: 무엇이 이 현상을 일으켰습니까?", output.getvalue())
                self.assertIn("진행: 답: 조건 누락", output.getvalue())
                self.assertIn("진행: 판정: 원인을 확인했습니다.", output.getvalue())
                self.assertNotIn('"evidence"', output.getvalue())
                self.assertNotIn("Reply with only this JSON", output.getvalue())
                self.assertNotIn("진행: 실행:", output.getvalue())
                self.assertEqual(len([x for x in saved["log"] if "question" in x]), 6)
                self.assertEqual(investigator.call_count, 6)
                self.assertIn('"cause": "what caused it"', investigator.call_args_list[1].args[1])

    def test_review_reads_the_fields_and_the_previous_cause(self):
        with patch.object(walk, "ask", side_effect=[reply("phenomenon", "결과 없음"), reply("cause", "조건 누락"), reply("cause", "출발점"),
                                                    reply("flow", "흐름"), reply("fix", "해결책")]), \
                patch.object(walk, "review", side_effect=[said(True), said("cause"), said("none")]) as review, \
                patch.object(walk.sys, "stdin", io.StringIO(json.dumps({**CHOICES, "현상": "x", "요청": "y", "대상": "z"}))), \
                contextlib.redirect_stdout(io.StringIO()):
            walk.start("claude")
        states = [call.args[2] for call in review.call_args_list]
        self.assertEqual(states[0], {"target": "z", "request": "y", "question": walk.Q_PHENOMENON.format(report="x", request="y"), "report": "x", "phenomenon": "결과 없음", "evidence": "기록이 그렇다", "checked": "기록을 읽음", "observations": []})
        self.assertEqual(states[1]["previous"], "결과 없음")
        self.assertEqual(states[2]["previous"], "조건 누락")
        self.assertEqual(set(review.call_args_list[0].args[1]), {"said", "grounds"})

    def test_cause_not_found_is_not_reported_as_root(self):
        output, _ = self.start("claude", [reply("phenomenon", "현상"), reply("cause", "조건 누락"), reply("cause", "조건 누락을 다시 말함"), reply("flow", "흐름"), reply("fix", "해결책")],
                               [said(True), said("cause"), said("same")])
        self.assertIn("## 더 앞선 원인을 확인하지 못해 여기서 멈춘 원인\n원인: 조건 누락", output)
        self.assertIn("## 현상에서 거슬러 올라간 원인\n1. 조건 누락\n", output)
        self.assertNotIn("## 근본 원인", output)

    def test_phenomenon_not_stated_twice_stops_with_saved_record(self):
        with self.assertRaisesRegex(walk.InvestigationStopped, "조사 중단: 질문"), contextlib.redirect_stderr(io.StringIO()):
            self.start("claude", [reply("phenomenon", "원인은 A")] * 2, [said(False), said(False)])
        saved = json.loads(next(self.root.glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(len([x for x in saved["log"] if "question" in x]), 2)
        self.assertIn(walk.Q_PHENOMENON_AGAIN, saved["error"])

    def test_failure_before_any_answer_is_recorded(self):
        with self.assertRaises(RuntimeError), contextlib.redirect_stderr(io.StringIO()):
            self.start("claude", [RuntimeError("claude 오류")], [])
        saved = json.loads(next(self.root.glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(saved["error"], "RuntimeError: claude 오류")

    def test_no_cause_at_all_is_not_reported_as_root(self):
        output, _ = self.start("claude", [reply("phenomenon", "현상"), reply("cause", "원인은 더 없음"), reply("flow", "흐름"), reply("fix", "해결책")], [said(True), said("none")])
        self.assertIn("## 원인을 찾지 못했습니다", output)
        self.assertNotIn("## 근본 원인", output)

    def test_review_asks_both_questions_once_and_checks_the_contract(self):
        run = self.run_state()
        questions = {"said": walk.J_CHAIN, "grounds": walk.J_GROUNDS}
        with patch.object(walk, "host_turn", return_value=('{"said": "none", "grounds": "true", "reason": "확인 근거"}', None)) as call:
            self.assertEqual(walk.review(run, questions, {"cause": "x"}), {"said": "none", "grounds": True, "reason": "확인 근거"})
        current, role, _, packet = call.call_args.args
        self.assertEqual(role, "reviewer")
        schema = packet["response_schema"]
        self.assertIs(current, run)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(packet["input"]["questions"]["said"]["options"], walk.J_CHAIN["criteria"])
        self.assertEqual(schema["properties"]["grounds"]["enum"], ["true", "false"])
        with patch.object(walk, "host_turn", side_effect=[('{"said": "모름", "grounds": "true", "reason": "확인 근거"}', None), ('{"said": "same", "grounds": "false", "reason": "확인 근거"}', None)]) as call:
            self.assertEqual(walk.review(run, questions, {"cause": "x"}), {"said": "same", "grounds": False, "reason": "확인 근거"})
        self.assertIn("`said` must be one of", call.call_args.args[3]["format_error"])
        with patch.object(walk, "host_turn", return_value=("판정 못 함", None)), self.assertRaisesRegex(ValueError, "두 번 어김"):
            walk.review(run, questions, {"cause": "x"})
        self.assertEqual([x["answer"] for x in run["log"]], [{"said": "none", "grounds": "true", "reason": "확인 근거"}, {"said": "same", "grounds": "false", "reason": "확인 근거"}])

    def test_answer_without_grounds_is_asked_again(self):
        output, investigator = self.start("claude", [reply("phenomenon", "현상"), reply("cause", "못 찾음", checked="없음"), reply("cause", "조건 누락"),
                                               reply("cause", "출발점"), reply("flow", "흐름"), reply("fix", "해결책")],
                                    [said(True), said("not found", grounds=False), said("cause"), said("none")])
        self.assertIn("## 근본 원인\n원인: 조건 누락", output)
        self.assertIn("## 현상에서 거슬러 올라간 원인\n1. 조건 누락\n", output)
        self.assertTrue(investigator.call_args_list[2].args[1].startswith(walk.Q_GROUNDS_AGAIN))

    def test_answer_without_grounds_twice_stops(self):
        with self.assertRaisesRegex(walk.InvestigationStopped, "조사 중단: 질문"), contextlib.redirect_stderr(io.StringIO()):
            self.start("claude", [reply("phenomenon", "현상")] + [reply("cause", "못 찾음", checked="없음")] * 2,
                       [said(True), said("not found", False), said("not found", False)])
        saved = json.loads(next(self.root.glob("*.json")).read_text(encoding="utf-8"))
        self.assertIn(walk.Q_GROUNDS_AGAIN, saved["error"])

    def test_reply_is_normalized_and_unreadable_json_is_asked_once_more(self):
        fenced = '```json\n{"Cause ": "조건 누락", "EVIDENCE": "기록", "checked": ["로그 읽음", "다시 실행"]}\n```'
        self.assertEqual(walk.fields(fenced, ("cause", "evidence", "checked")),
                         {"cause": "조건 누락", "evidence": "기록", "checked": "로그 읽음\n다시 실행"})
        for bad in ("JSON 없음", '{"cause": "x", "evidence": "y"}', '{"cause": "", "evidence": "y", "checked": "z"}', "[1, 2]"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                walk.fields(bad, ("cause", "evidence", "checked"))
        with patch.object(walk, "ask", side_effect=[("원인은 조건 누락입니다", "조건 누락"), reply("cause", "조건 누락")]) as ask, \
                patch.object(walk, "review", return_value=said("cause")):
            answer, _ = walk.judged(self.run_state(), "질문", "cause", walk.J_CHAIN, {})
        self.assertEqual(answer["cause"], "조건 누락")
        self.assertTrue(ask.call_args_list[1].args[1].startswith("답을 요청한 형식"))
        with patch.object(walk, "ask", side_effect=[("아님", "답"), ("또 아님", "답")]), patch.object(walk, "review") as review, self.assertRaises(ValueError):
            walk.judged(self.run_state(), "질문", "cause", walk.J_CHAIN, {})
        review.assert_not_called()


    def test_review_gets_only_this_questions_actual_tool_results(self):
        run = self.run_state()
        observation = {"command": "inspect", "aggregated_output": "observed value", "exit_code": 0}
        run["log"].append({"observation": observation})
        def answer(*args):
            run["log"].append({"observation": {"tool": "read", "output": "current result"}})
            return reply("cause", "결과")
        with patch.object(walk, "ask", side_effect=answer), patch.object(walk, "review", return_value=said("cause")) as review:
            walk.judged(run, "질문", "cause", walk.J_CHAIN, {"previous": "현상"})
        self.assertEqual(review.call_args.args[2]["observations"], [{"tool": "read", "output": "current result"}])

    def test_cause_receives_only_cited_prior_questions_and_current_checks(self):
        run = self.run_state()
        first = {"tool": "Read", "output": "접수 2건"}
        other = {"tool": "Read", "output": "다른 질문의 자료"}
        current = {"tool": "Read", "output": "출고 0건"}
        for observation in (first, other):
            run["log"].extend([{"observation": observation}, {"question": "이전 질문", "answer": "이전 답"}])
        def answer(*_):
            run["log"].extend([{"observation": current}, {"question": "이번 질문", "answer": "이번 답"}])
            return json.dumps({"cause": "재고 부족", "evidence": "접수 2건, 출고 0건", "checked": "출고 조회", "prior_questions": [1]}), "재고 부족"
        with patch.object(walk, "ask", side_effect=answer), patch.object(walk, "review", return_value=said("cause")) as review:
            walk.judged(run, "원인 질문", "cause", walk.J_CHAIN, {"previous": "현상"})
        state = review.call_args.args[2]
        self.assertEqual(state["observations"], [current])
        self.assertEqual(state["earlier_observations"], {1: [first]})
        for invalid in ([0], [3], [True], "1"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                walk.fields(json.dumps({"cause": "답", "prior_questions": invalid}), ("cause",), 2)

    def test_reviewer_receives_the_complete_results_including_middle_evidence(self):
        run = self.run_state()
        evidence = {"tool": "exec", "output": "x" * 3500 + "\n중간에 있는 원인 근거\n" + "y" * 3500}
        observations = [evidence] + [{"tool": "exec", "output": "z" * 6000} for _ in range(7)]

        def answer(*args):
            run["log"].extend({"observation": result} for result in observations)
            return reply("cause", "원인 확인")

        with patch.object(walk, "ask", side_effect=answer), \
                patch.object(walk, "host_turn", return_value=('{"said": "cause", "grounds": "true", "reason": "확인 근거"}', None)) as reviewer:
            walk.judged(run, "원인", "cause", walk.J_CHAIN, {"previous": "현상"})

        payload = reviewer.call_args.args[3]["input"]
        actual = payload["state"]["observations"]
        self.assertTrue(any("중간에 있는 원인 근거" in str(result) for result in actual))
        self.assertEqual(actual, observations)

    def test_phenomenon_rewrite_retains_this_steps_original_inspection(self):
        run = self.run_state()
        observed = {"tool": "read", "output": "actual phenomenon"}
        def answer(_run, question):
            if not any("observation" in x for x in run["log"]):
                run["log"].append({"observation": observed})
            return reply("phenomenon", "phenomenon", summary="현상을 확인했습니다.")
        with patch.object(walk, "ask", side_effect=answer), patch.object(walk, "review", side_effect=[said(False), said(True)]) as review:
            walk.judged(run, "question", "phenomenon", walk.J_PHENOMENON, {}, again=walk.Q_PHENOMENON_AGAIN, grounds=walk.J_SEEN)
        self.assertEqual(review.call_args_list[0].args[2]["observations"], review.call_args_list[1].args[2]["observations"])
        self.assertEqual(review.call_args_list[1].args[1]["grounds"], walk.J_SEEN)

    def test_app_handoff_for_start_and_recheck_uses_original_evidence_and_fresh_reviewers(self):
        script = str(Path(walk.__file__).resolve())
        env = dict(os.environ, TEMP=str(self.root), TMP=str(self.root), TMPDIR=str(self.root))
        command = [sys.executable, "-B", script]
        launch = {"env": env, "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
        evidence = {"tool": "host document reader", "output": "record-0123456789 " * 6000 + "중간 단서" + "xyz " * 17000}
        actors = set()
        run_id = None

        def send(ticket, envelope, *, ok=True):
            sent = subprocess.run(command + ["reply", run_id, ticket], **launch, text=True, encoding="utf-8",
                                  input=json.dumps(envelope, ensure_ascii=False), capture_output=True)
            self.assertEqual(sent.returncode == 0, ok, sent.stderr)
            return sent.stderr

        submissions = [
            ("investigator", reply("phenomenon", "현상")), ("reviewer", {"said": "true", "grounds": "true"}),
            ("investigator", reply("cause", "원인")), ("reviewer", {"said": "cause", "grounds": "true"}),
            ("investigator", reply("cause", "시작점")), ("reviewer", {"said": "none", "grounds": "true"}),
            ("investigator", reply("flow", "흐름")), ("investigator", reply("fix", "해결책"))]
        for phase, turns in (("start", submissions), ("recheck", [
                ("investigator", reply("result", "두 사례 모두 정상")), ("reviewer", {"said": "gone", "grounds": "true"})])):
            args = ["start", "another-app"] if phase == "start" else ["recheck", run_id]
            stdin = json.dumps({**CHOICES, "현상": "현상", "요청": "사용자 요청", "대상": "fixture"}) if phase == "start" else "원인 수정"
            with subprocess.Popen(command + args, **launch, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, encoding="utf-8") as driver:
                try:
                    driver.stdin.write(stdin)
                    driver.stdin.close()
                    first = driver.stdout.readline()
                    self.assertIn("기록 파일: ", first)
                    record = Path(first.strip().split("기록 파일: ", 1)[1])
                    run_id = record.stem
                    last_ticket = None
                    investigator = phase + "-investigator"
                    for index, (role, answer) in enumerate(turns):
                        deadline = time.monotonic() + 6
                        while time.monotonic() < deadline:
                            info = json.loads(subprocess.check_output(command + ["status", run_id], **launch))
                            if info["status"] == "waiting" and info["ticket"] != last_ticket:
                                break
                        else:
                            self.fail(f"Host did not get its next assignment: {info}")
                        ticket = last_ticket = info["ticket"]
                        self.assertEqual(info["role"], role)
                        packet = json.loads(Path(info["packet"]).read_text(encoding="utf-8"))
                        self.assertEqual(info["model"], CHOICES["조사자 모델" if role == "investigator" else "판정자 모델"])
                        self.assertEqual(info["mode"], CHOICES["조사 방식"])
                        if role == "investigator":
                            answer, summary = answer
                            if index:
                                self.assertEqual(info["resume"], investigator)
                            else:
                                self.assertNotIn("resume", info)
                                self.assertEqual(packet["history"], [])
                            if actors:
                                self.assertIn("새 세션", send(ticket, {"session": next(iter(actors)), "answer": answer}, ok=False))
                            self.assertIn("선택된 모델", send(ticket, {"session": investigator, "answer": answer, "model": "wrong-model", "progress_ko": summary}, ok=False))
                            self.assertIn("progress_ko", send(ticket, {"session": investigator, "answer": answer, "model": info["model"]}, ok=False))
                            envelope = {"session": investigator, "answer": answer, "progress_ko": summary, "observations": [evidence]}
                        else:
                            self.assertNotIn("resume", info)
                            self.assertNotIn("history", packet)
                            self.assertEqual(packet["input"]["state"]["observations"], [evidence])
                            answer["reason"] = "독립적으로 원자료의 중간 단서를 확인했습니다."
                            for invalid_session in [investigator, *actors]:
                                self.assertIn("새 세션", send(ticket, {"session": invalid_session, "answer": answer}, ok=False))
                            session = "reviewer-" + ticket
                            actors.add(session)
                            envelope = {"session": session, "answer": answer}
                        envelope["model"] = info["model"]
                        send(ticket, envelope)
                        send(ticket, envelope)  # interrupted acknowledgement can be retried
                    self.assertEqual(driver.wait(5), 0, driver.stderr.read())
                    state = json.loads(subprocess.check_output(command + ["status", run_id], **launch))
                    self.assertEqual(state["status"], "done")
                    self.assertIn("근본 원인" if phase == "start" else "닫힘", state["result"])
                finally:
                    if driver.poll() is None:
                        driver.kill()
                        driver.wait()
        self.assertEqual(len(actors), 4)

    def test_interrupted_driver_and_unavailable_host_are_reported(self):
        run = self.run_state()
        walk.save(run)
        self.assertIn("중단", walk.status(run["id"])["error"])
        with walk.owner(run["id"]):
            with self.assertRaises(walk.RunActive):
                with walk.owner(run["id"]):
                    self.fail("A second driver acquired the run")
            def failure():
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    assignment = walk.status(run["id"])
                    if assignment["status"] == "waiting":
                        walk.submit(run["id"], assignment["ticket"], {"error": "앱의 독립 세션을 열 수 없음"})
                        return
                    time.sleep(0.01)
            worker = threading.Thread(target=failure)
            worker.start()
            with self.assertRaises(walk.InvestigationStopped), walk.recorded(run):
                walk.host_turn(run, "reviewer", "판정", {})
            worker.join()
        self.assertIn("독립 세션", walk.status(run["id"])["error"])

    def test_legacy_recheck_uses_current_host_instead_of_legacy_cli_session(self):
        run = self.run_state()
        del run["app"]
        run["session"] = "retired-cli"
        run["asked"] = True
        with patch.object(walk, "host_turn", return_value="답") as call:
            self.assertEqual(walk.respond(run, "질문", "지시"), "답")
        _, role, _, payload = call.call_args.args
        self.assertEqual(role, "investigator")
        self.assertEqual(payload["request"], run["input"])
        self.assertNotIn("retired-cli", json.dumps(payload))

    def test_each_turn_and_judgment_records_its_time(self):
        run = self.run_state()
        run["log"].append({"question": "옛 질문", "answer": "옛 답"})  # recorded before times were kept
        (self.root / "test.json").write_text(json.dumps(run, ensure_ascii=False), encoding="utf-8")
        with patch.object(walk, "respond", return_value=reply("result", "다시 해 보니 결과가 나옴")), \
                patch.object(walk, "host_turn", return_value=('{"said": "gone", "grounds": "true", "reason": "확인 근거"}', None)), \
                patch.object(walk.time, "time", side_effect=[100, 112, 200, 203]), \
                patch.object(walk.sys, "stdin", io.StringIO("조건 반영")), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            walk.recheck("test")
        saved = json.loads((self.root / "test.json").read_text(encoding="utf-8"))
        self.assertEqual([e["seconds"] for e in saved["log"] if "seconds" in e], [12, 3])
        self.assertIn("재발 판정: 닫힘", output.getvalue())
        self.assertIn("걸린 시간(이번 실행): 조사 에이전트 0분 12초, 판정 0분 3초\n진행 번호: test", output.getvalue())
        self.assertEqual(saved["log"][0]["question"], "옛 질문")
        self.assertIn("진행: 질문 2: 원래 사례", output.getvalue())
        self.assertNotIn("옛 질문", output.getvalue())

    def test_watch_wakes_the_agent_only_at_stage_starts_and_ends_long_stages_and_the_end(self):
        out = self.root / "output"
        out.write_text("진행: 기록 파일: x\n진행: 질문 1: 현상\n", encoding="utf-8")
        def write():
            for wait, text in ((0.1, "진행: 조사 에이전트: 읽는 중\n"), (0.8, "진행: 판정: {}\n진행: 질문 2: 원인\n"),
                               (1.2, "# 조사 결과\n\n진행 번호: id\n")):
                time.sleep(wait - (time.monotonic() - begin))
                with out.open("a", encoding="utf-8") as file:
                    file.write(text)
        begin = time.monotonic()
        writer = threading.Thread(target=write)
        writer.start()
        with patch.multiple(walk, INTERIM=0.3, SETTLE=0.05, POLL=0.02), contextlib.redirect_stdout(io.StringIO()) as output:
            walk.watch(out)
        writer.join()
        lines = output.getvalue().splitlines()
        waiting = "진행 중: 조사 결과를 기다리고 있습니다."
        self.assertIn(waiting, lines)
        self.assertEqual([line for line in lines if line != waiting], ["단계: 1~2줄", "중간 보고: 3~3줄", "단계: 4~5줄", "끝: 6~8줄"])



if __name__ == "__main__":
    unittest.main()
