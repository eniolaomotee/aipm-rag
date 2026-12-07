"""AIPM generation component: grounded, cited, abstaining answers from retrieved context.

Written by Nicolas for the PM Assistant team project. See NOTICE.md in this
package for where it came from and what was changed when it was brought into
this repository.
"""

from .clients import GenerationUnavailable, LLMClient, LLMResponse, OllamaClient
from .config import DEFAULT_ABSTENTION_MESSAGE, GenerationConfig
from .generator import generate_answer
from .service import answer_question, answer_with_retriever
from .schema import MODEL_OUTPUT_SCHEMA, RESPONSE_SCHEMA, is_valid_response

__all__ = [
    "answer_question", "answer_with_retriever", "generate_answer", "GenerationConfig", "GenerationUnavailable", "LLMClient", "LLMResponse", "OllamaClient",
    "MODEL_OUTPUT_SCHEMA", "RESPONSE_SCHEMA", "DEFAULT_ABSTENTION_MESSAGE", "is_valid_response",
]
__version__ = "0.1.0"
