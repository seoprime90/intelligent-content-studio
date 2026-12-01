"""Multi-Provider AI & Decision Intelligence package."""

from icpe.ai.capabilities import AICapabilityType, CapabilityRegistry, CapabilitySpec
from icpe.ai.contracts import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionQuestion,
    DecisionResponse,
    LLMTextResponse,
    NoulAnswer,
    NoulQuestion,
    ProviderCapabilityDecl,
    ProviderHealthResult,
    ScoreAnswer,
    ScoreQuestion,
    TokenUsage,
)
from icpe.ai.cost import CostCalculator, UsageTracker
from icpe.ai.exceptions import (
    AIProviderError,
    BudgetExceededError,
    IncompatibleCapabilityError,
    MalformedProviderOutputError,
    NoCompatibleProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from icpe.ai.health import ProviderHealthMonitor
from icpe.ai.registry import ModelRegistry, ProviderRegistry, TaskProfileRegistry
from icpe.ai.router import AIRequestLogger, FallbackManager, RoutedExecutionResult, TaskRouter

__all__ = [
    "AICapabilityType",
    "AIProviderError",
    "AIRequestLogger",
    "BudgetExceededError",
    "CapabilityRegistry",
    "CapabilitySpec",
    "ChoiceAnswer",
    "ChoiceQuestion",
    "CostCalculator",
    "DecisionQuestion",
    "DecisionResponse",
    "FallbackManager",
    "IncompatibleCapabilityError",
    "LLMTextResponse",
    "MalformedProviderOutputError",
    "ModelRegistry",
    "NoCompatibleProviderError",
    "NoulAnswer",
    "NoulQuestion",
    "ProviderCapabilityDecl",
    "ProviderHealthMonitor",
    "ProviderHealthResult",
    "ProviderRateLimitError",
    "ProviderRegistry",
    "ProviderTimeoutError",
    "RoutedExecutionResult",
    "ScoreAnswer",
    "ScoreQuestion",
    "TaskProfileRegistry",
    "TaskRouter",
    "TokenUsage",
    "UsageTracker",
]
