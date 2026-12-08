"""
Defense AO Qualifier — Agentic qualification pipeline for French defense procurement.
Uses Claude claude-sonnet-4-6 with multi-step reasoning and tool use.
"""

import anthropic
import json
import time
from dataclasses import dataclass, asdict
from typing import Optional
from datetime import datetime
import unicodedata


# ── Tool definitions (function calling) ─────────────────────────────────────

TOOLS = [
    {
        "name": "score_criterion",
        "description": (
            "Record a scored evaluation for a specific qualification criterion. "
            "Call this once per criterion after analysis."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "criterion": {
                    "type": "string",
                    "description": "Criterion name (e.g. 'conformite_reglementaire', 'fit_strategique')"
                },
                "score": {
                    "type": "integer",
                    "description": "Score from 0 to 10",
                    "minimum": 0,
                    "maximum": 10
                },
                "justification": {
                    "type": "string",
                    "description": "2-3 sentence justification grounded in the document"
                },
                "evidence": {"type":"string", "description":"Exact supporting quotation from the input document"},
                "red_flags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of blocking issues identified, if any"
                }
            },
            "required": ["criterion", "score", "justification", "red_flags", "evidence"]
        }
    },
    {
        "name": "extract_metadata",
        "description": "Extract structured metadata from the AO document.",
        "input_schema": {
            "type": "object",
            "properties": {
                "reference": {"type": "string", "description": "AO reference number"},
                "entite_adjudicatrice": {"type": "string"},
                "objet": {"type": "string", "description": "Short description of the contract object"},
                "valeur_estimee": {"type": "string", "description": "Estimated contract value (€)"},
                "date_limite_remise": {"type": "string", "description": "Submission deadline"},
                "duree_marche": {"type": "string"},
                "classification": {"type": "string", "description": "Security classification if mentioned"},
                "procedure": {"type": "string", "description": "Procurement procedure type"}
            },
            "required": ["reference", "entite_adjudicatrice", "objet", "valeur_estimee", "date_limite_remise"]
        }
    },
    {
        "name": "emit_go_nogo",
        "description": "Emit the final Go/No-Go recommendation with synthesis.",
        "input_schema": {
            "type": "object",
            "properties": {
                "decision": {
                    "type": "string",
                    "enum": ["GO", "NO-GO", "GO CONDITIONNEL"],
                    "description": "Final qualification decision"
                },
                "score_global": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 100,
                    "description": "Weighted global score out of 100"
                },
                "synthese": {
                    "type": "string",
                    "description": "Executive summary (3-5 sentences) for the account team"
                },
                "conditions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Required conditions if GO CONDITIONNEL, else empty list"
                },
                "next_steps": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Recommended immediate next steps"
                }
            },
            "required": ["decision", "score_global", "synthese", "conditions", "next_steps"]
        }
    }
]


# ── Data structures ──────────────────────────────────────────────────────────

@dataclass
class CriterionScore:
    criterion: str
    score: int
    justification: str
    red_flags: list[str]
    evidence: str = ""

@dataclass
class AOMetadata:
    reference: str
    entite_adjudicatrice: str
    objet: str
    valeur_estimee: str
    date_limite_remise: str
    duree_marche: str = "N/A"
    classification: str = "Non précisé"
    procedure: str = "N/A"

@dataclass
class QualificationReport:
    metadata: AOMetadata
    criteria_scores: list[CriterionScore]
    decision: str
    score_global: int
    synthese: str
    conditions: list[str]
    next_steps: list[str]
    tokens_used: int
    processing_time_s: float
    generated_at: str


# Demo policy: higher scores are better, including the risk criterion.
WEIGHTS = {"conformite_reglementaire":30, "fit_strategique":25,
           "faisabilite_technique":20, "attractivite_commerciale":15, "risques":10}

def _text(value):
    return isinstance(value,str) and bool(value.strip())

def _strings(value):
    return isinstance(value,list) and all(_text(v) for v in value)

def _normalize(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())

def validated_criterion(payload, document):
    expected = {"criterion","score","justification","red_flags","evidence"}
    if not isinstance(payload,dict) or set(payload) != expected:
        raise ValueError("Invalid criterion fields")
    if (not isinstance(payload["criterion"],str) or payload["criterion"] not in WEIGHTS
            or type(payload["score"]) is not int or not 0 <= payload["score"] <= 10
            or not _text(payload["justification"]) or not _strings(payload["red_flags"])):
        raise ValueError("Invalid criterion value")
    quote = payload["evidence"]
    if not _text(quote) or len(_normalize(quote)) < 12 or _normalize(quote) not in _normalize(document):
        raise ValueError("Missing or unsupported evidence; manual review required")
    return CriterionScore(**payload)

def deterministic_decision(criteria):
    items = list(criteria)
    if len(items) != len(WEIGHTS) or {c.criterion for c in items} != set(WEIGHTS):
        raise ValueError("Incomplete or duplicate criteria; manual review required")
    if any(type(c.score) is not int or not 0 <= c.score <= 10 or not _text(c.evidence)
           or not _strings(c.red_flags) for c in items):
        raise ValueError("Invalid criteria; manual review required")
    # Integer arithmetic with half-up rounding, not Python banker's rounding.
    score = (sum(WEIGHTS[c.criterion]*c.score for c in items)+5)//10
    veto = any(c.red_flags for c in items)
    return score, ("NO-GO" if veto or score < 40 else "GO CONDITIONNEL" if score < 65 else "GO")


# ── Prompts ──────────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """Tu es un expert en qualification d'appels d'offres pour le secteur défense et sécurité national français.
Tu travailles pour une entreprise de conseil technologique (type ServiceNow, AWS, ou éditeur logiciel) qui répond à des marchés publics défense.

Ta mission est d'analyser un document d'appel d'offres et de produire une qualification rigoureuse selon 5 critères :

1. **conformite_reglementaire** — Exigences PSSIE, RGS, IGI 1300, hébergement souverain, qualification SecNumCloud, données sensibles
2. **fit_strategique** — Alignement avec les capacités de l'entreprise, références sectorielles, positionnement compétitif
3. **faisabilite_technique** — Complexité de l'implémentation, délais, dépendances techniques, intégration avec SI existant
4. **attractivite_commerciale** — Valeur du marché, marges estimées, durée, opportunités de renouvellement
5. **risques** — Risques contractuels, pénalités, dépendances clients, concurrence identifiée

Pour chaque critère : utilise l'outil `score_criterion`.
Pour les métadonnées : utilise `extract_metadata`.
Pour la décision finale : utilise `emit_go_nogo`.

Sois précis, factuel, et ancre chaque score dans le texte du document. Fournis une citation exacte dans evidence pour chaque critère. Un score élevé est favorable, y compris pour risques. Les red_flags sont des blocages. Le score et la décision finaux seront recalculés par le code.
Ne commente pas ton processus — exécute directement les outils dans le bon ordre."""


# ── Core agent ───────────────────────────────────────────────────────────────

class AOQualifierAgent:
    def __init__(self, api_key: Optional[str] = None, *, max_turns: int = 8, max_total_tokens: int = 32000, deadline_seconds: float = 90):
        if not (1 <= max_turns <= 32 and 1 <= max_total_tokens <= 1000000
                and 0 < deadline_seconds <= 600):
            raise ValueError("Invalid execution budget")
        self.max_turns = max_turns
        self.max_total_tokens = max_total_tokens
        self.deadline_seconds = deadline_seconds
        self.client = anthropic.Anthropic(api_key=api_key, max_retries=0)
        self.model = "claude-sonnet-4-6"

    def qualify(self, ao_text: str) -> QualificationReport:
        """Run the full multi-step qualification pipeline on an AO document."""

        start = time.time()
        messages = [{"role": "user", "content": f"Voici le document d'appel d'offres à qualifier :\n\n---\n{ao_text}\n---\n\nProcède à la qualification complète."}]

        metadata = None
        criteria_scores = []
        go_nogo = None
        total_tokens = 0

        # Agentic loop — continue until model stops using tools
        deadline = time.monotonic() + self.deadline_seconds
        seen_calls = set()
        for _ in range(self.max_turns):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or total_tokens >= self.max_total_tokens:
                raise RuntimeError("Agent execution budget exhausted")
            response = self.client.messages.create(
                model=self.model,
                max_tokens=min(4096, self.max_total_tokens - total_tokens),
                timeout=remaining,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                messages=messages
            )

            total_tokens += response.usage.input_tokens + response.usage.output_tokens
            if total_tokens > self.max_total_tokens or time.monotonic() >= deadline:
                raise RuntimeError("Agent execution budget exhausted")
            if response.stop_reason not in ("tool_use", "end_turn"):
                raise RuntimeError("Agent response incomplete")

            # Collect tool calls from this turn
            tool_uses = [b for b in response.content if b.type == "tool_use"]
            tool_results = []

            for tool_use in tool_uses:
                name = tool_use.name
                inp = tool_use.input
                signature = (tool_use.name, json.dumps(inp, sort_keys=True))
                if signature in seen_calls:
                    raise RuntimeError("Repeated tool call")
                seen_calls.add(signature)

                if name == "extract_metadata":
                    required = {"reference","entite_adjudicatrice","objet","valeur_estimee","date_limite_remise"}
                    if metadata is not None or not isinstance(inp,dict) or not required <= set(inp) or set(inp)-set(AOMetadata.__dataclass_fields__) or not all(_text(v) for v in inp.values()):
                        raise ValueError("Invalid or duplicate metadata")
                    metadata = AOMetadata(**inp)
                    result = {"status": "ok", "message": "Métadonnées enregistrées."}

                elif name == "score_criterion":
                    cs = validated_criterion(inp, ao_text)
                    if any(c.criterion == cs.criterion for c in criteria_scores):
                        raise ValueError("Duplicate criterion")
                    criteria_scores.append(cs)
                    result = {"status": "ok", "message": f"Score {inp['criterion']} = {inp['score']}/10 enregistré."}

                elif name == "emit_go_nogo":
                    if go_nogo is not None or not isinstance(inp,dict) or set(inp) != {"decision","score_global","synthese","conditions","next_steps"} or inp["decision"] not in ("GO","NO-GO","GO CONDITIONNEL") or type(inp["score_global"]) is not int or not 0 <= inp["score_global"] <= 100 or not _text(inp["synthese"]) or not _strings(inp["conditions"]) or not _strings(inp["next_steps"]):
                        raise ValueError("Invalid or duplicate recommendation")
                    deterministic_decision(criteria_scores)
                    go_nogo = inp
                    result = {"status": "ok", "message": "Décision finale enregistrée."}

                else:
                    result = {"status": "error", "message": f"Outil inconnu : {name}"}

                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tool_use.id,
                    "content": json.dumps(result)
                })

            # Append assistant turn + tool results to history
            messages.append({"role": "assistant", "content": response.content})
            if tool_results:
                messages.append({"role": "user", "content": tool_results})

            # Exit when model stops calling tools
            if response.stop_reason == "end_turn" and not tool_uses:
                break
            if not tool_uses:
                raise RuntimeError("Agent response incomplete")
        else:
            raise RuntimeError("Agent iteration limit reached")

        if not metadata or not go_nogo:
            raise RuntimeError("Pipeline incomplet : métadonnées ou décision manquantes.")

        score, decision = deterministic_decision(criteria_scores)
        return QualificationReport(
            metadata=metadata,
            criteria_scores=criteria_scores,
            decision=decision,
            score_global=score,
            synthese="Recommandation calculée par la politique de démonstration ; validation humaine requise.",
            conditions=["Revue humaine des preuves et des blocages."],
            next_steps=["Vérifier les citations et confirmer les critères avec un décideur."],
            tokens_used=total_tokens,
            processing_time_s=round(time.time() - start, 2),
            generated_at=datetime.now().isoformat()
        )


# ── Report renderer ──────────────────────────────────────────────────────────

def render_report(report: QualificationReport) -> str:
    """Render a qualification report as a readable markdown string."""

    DECISION_EMOJI = {"GO": "✅", "NO-GO": "❌", "GO CONDITIONNEL": "⚠️"}
    emoji = DECISION_EMOJI.get(report.decision, "❓")

    lines = [
        f"# Rapport de Qualification AO — {report.metadata.reference}",
        f"*Généré le {report.generated_at[:10]} | {report.tokens_used} tokens | {report.processing_time_s}s*",
        "",
        "## 📋 Métadonnées",
        f"- **Entité** : {report.metadata.entite_adjudicatrice}",
        f"- **Objet** : {report.metadata.objet}",
        f"- **Valeur estimée** : {report.metadata.valeur_estimee}",
        f"- **Date limite** : {report.metadata.date_limite_remise}",
        f"- **Durée** : {report.metadata.duree_marche}",
        f"- **Classification** : {report.metadata.classification}",
        f"- **Procédure** : {report.metadata.procedure}",
        "",
        "## 📊 Scores par critère",
        ""
    ]


    for cs in report.criteria_scores:
        weight = WEIGHTS.get(cs.criterion, 20)
        bar = "█" * cs.score + "░" * (10 - cs.score)
        lines.append(f"### {cs.criterion.replace('_', ' ').title()} (pondération {weight}%)")
        lines.append(f"**Score : {cs.score}/10** `{bar}`")
        lines.append(f"> {cs.justification}")
        if cs.red_flags:
            lines.append("")
            for flag in cs.red_flags:
                lines.append(f"🚩 {flag}")
        lines.append("")

    lines += [
        "## 🎯 Décision",
        f"### {emoji} {report.decision} — Score global : {report.score_global}/100",
        "",
        f"{report.synthese}",
        ""
    ]

    if report.conditions:
        lines.append("### Conditions requises")
        for c in report.conditions:
            lines.append(f"- {c}")
        lines.append("")

    lines.append("### Prochaines étapes")
    for ns in report.next_steps:
        lines.append(f"1. {ns}")

    return "\n".join(lines)
