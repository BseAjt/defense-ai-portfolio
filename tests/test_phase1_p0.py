"""Offline regression tests: no SDK installation, credentials or network."""
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest.mock import Mock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
def load(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    with patch.dict(sys.modules, {"anthropic": types.SimpleNamespace(Anthropic=Mock)}):
        spec.loader.exec_module(module)
    return module

def response(reason="tool_use", blocks=(), tokens=2):
    return types.SimpleNamespace(stop_reason=reason, content=list(blocks),
        usage=types.SimpleNamespace(input_tokens=tokens, output_tokens=1))

def block(name, payload):
    return types.SimpleNamespace(type="tool_use", name=name, input=payload, id="test")

class PreflightTests(unittest.TestCase):
    def test_denied_never_transmitted(self):
        for prefix in ("", "defense-portfolio-projects/"):
            m = load(prefix+"defense-incident-classifier/src/classifier.py", "classifier"+str(len(prefix)))
            agent = m.IncidentClassifier()
            for value, approved in [("ordinary synthetic incident", False),
                                    ("classified example: classifié", True),
                                    ("DIFFUSION   RESTREINTE", True),
                                    ("", True), ("x"*16001, True)]:
                with self.subTest(prefix=prefix, approved=approved, length=len(value)):
                    result = agent.classify_streaming(value, approved_for_external=approved)
                    self.assertTrue(result.sovereign_flag)
                    self.assertEqual(result.tokens_used, 0)
                    self.assertIn("CSIRT", result.assigned_team)
            agent.client.messages.stream.assert_not_called()

    def test_approved_synthetic_input_reaches_mock(self):
        m = load("defense-incident-classifier/src/classifier.py", "classifier_allowed")
        agent = m.IncidentClassifier()
        agent.client.messages.stream.side_effect = RuntimeError("mock transport")
        with self.assertRaisesRegex(RuntimeError, "mock transport"):
            agent.classify_streaming("Synthetic printer issue", approved_for_external=True, show_stream=False)
        agent.client.messages.stream.assert_called_once()

    def test_batch_defaults_to_no_external_call(self):
        m = load("defense-incident-classifier/src/classifier.py", "classifier_batch")
        agent = m.IncidentClassifier()
        agent.classify_batch([{"description":"Synthetic printer issue","approved_for_external":True}])
        agent.client.messages.stream.assert_not_called()

class BoundsTests(unittest.TestCase):
    def instances(self, **kwargs):
        m = load("defense-ao-qualifier/src/qualifier.py", "qualifier")
        a = m.AOQualifierAgent(**kwargs)
        yield a, lambda: a.qualify("synthetic notice"), m
        for prefix in ("", "defense-portfolio-projects/"):
            m = load(prefix+"defense-contract-analyzer/src/analyzer.py", "analyzer"+str(len(prefix)))
            a = m.ContractAnalyzer(**kwargs)
            def run(a=a,m=m):
                with patch.object(m, "load_pdf_as_base64", return_value="ZmljdGlvbg=="):
                    return a.analyze_pdf("synthetic.pdf")
            yield a, run, m

    def test_iteration_limit(self):
        for agent, run, _ in self.instances(max_turns=2):
            agent.client.messages.create.side_effect = [
                response(blocks=[block("unknown", {"n":1})]),
                response(blocks=[block("unknown", {"n":2})])]
            with self.assertRaisesRegex(RuntimeError,"iteration limit"):
                run()
            self.assertEqual(agent.client.messages.create.call_count, 2)

    def test_repeated_tool(self):
        for agent, run, _ in self.instances():
            agent.client.messages.create.return_value = response(blocks=[block("unknown", {})])
            with self.assertRaisesRegex(RuntimeError,"Repeated tool"):
                run()
            self.assertEqual(agent.client.messages.create.call_count, 2)

    def test_token_budget(self):
        for agent, run, _ in self.instances(max_total_tokens=5):
            agent.client.messages.create.return_value = response(tokens=10)
            with self.assertRaisesRegex(RuntimeError,"budget"):
                run()
            self.assertEqual(agent.client.messages.create.call_count, 1)
            self.assertEqual(agent.client.messages.create.call_args.kwargs["max_tokens"], 5)

    def test_deadline(self):
        for agent, run, m in self.instances(deadline_seconds=1):
            with patch.object(m.time, "monotonic", side_effect=[0,2]):
                with self.assertRaisesRegex(RuntimeError,"budget"):
                    run()
            agent.client.messages.create.assert_not_called()

    def test_transport_error_no_retry(self):
        for agent, run, _ in self.instances():
            agent.client.messages.create.side_effect = TimeoutError("mock timeout")
            with self.assertRaises(TimeoutError):
                run()
            agent.client.messages.create.assert_called_once()

    def test_incomplete_response(self):
        for agent, run, _ in self.instances():
            agent.client.messages.create.return_value = response(reason="max_tokens")
            with self.assertRaisesRegex(RuntimeError,"incomplete"):
                run()
            agent.client.messages.create.assert_called_once()

    def test_missing_verdict(self):
        for agent, run, _ in self.instances():
            agent.client.messages.create.return_value = response(reason="end_turn")
            with self.assertRaises(RuntimeError):
                run()

if __name__ == "__main__":
    unittest.main()
