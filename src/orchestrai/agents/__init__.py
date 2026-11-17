"""Specialist agents and the registries that group them.

All agents are deterministic except ``ocr_docling``, which runs real OCR (Docling).
"""

from orchestrai.agents.base import Agent, AgentRegistry
from orchestrai.agents.kyc import mock_connector_a, mock_connector_b
from orchestrai.agents.ocr import DoclingOcrAgent, ocr_fallback, ocr_primary
from orchestrai.agents.retrieval import RetrievalAgent
from orchestrai.agents.risk import RiskAgent
from orchestrai.agents.synthesis import SynthesisAgent
from orchestrai.agents.validation import DocumentValidationAgent, ValidationAgent
from orchestrai.clock import Clock, now
from orchestrai.retrieval.base import Retriever
from orchestrai.retrieval.keyword import KeywordRetriever


def build_default_registry(retriever: Retriever | None = None, clock: Clock = now) -> AgentRegistry:
    """Register every v1 agent: primaries first, alternates after them."""
    registry = AgentRegistry()
    registry.register(ocr_primary(), primary=True)
    registry.register(ocr_fallback())
    registry.register(ValidationAgent(clock), primary=True)
    registry.register(RetrievalAgent(retriever or KeywordRetriever()), primary=True)
    registry.register(mock_connector_a(), primary=True)
    registry.register(mock_connector_b())
    registry.register(RiskAgent(clock), primary=True)
    registry.register(SynthesisAgent(), primary=True)
    return registry


def build_baseline1_registry(ocr_agent: Agent | None = None, clock: Clock = now) -> AgentRegistry:
    """The two Baseline 1 agents: Docling OCR and document validation (no alternates)."""
    registry = AgentRegistry()
    registry.register(ocr_agent or DoclingOcrAgent(), primary=True)
    registry.register(DocumentValidationAgent(clock), primary=True)
    return registry

