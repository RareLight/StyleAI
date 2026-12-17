"""One lazy, in-process llama.cpp context, shared across metadata jobs."""

import sys
import threading

from config import DEFAULT_MAX_TOKENS
from services import vision_models
from .local_chat import ChatCompletionProvider


class BundledVisionProvider(ChatCompletionProvider):
    def _runtime_options(self, request):
        return {
            "temperature": request.temperature,
            "top_p": 0.9,
            "max_tokens": request.max_tokens or DEFAULT_MAX_TOKENS,
            "stream": False,
        }

    def __init__(self):
        super().__init__()
        self.provider_name = "StyleAI (llama.cpp)"
        self._lock = threading.RLock()
        self._key = None
        self._runtime = None

    @staticmethod
    def check_runtime():
        # Exercise both ctypes loaders before offering multi-GB downloads.
        from llama_cpp import Llama, mtmd_cpp
        from llama_cpp.llama_chat_format import Qwen25VLChatHandler

        return Llama, Qwen25VLChatHandler, mtmd_cpp

    def list_available_model_details(self):
        self.check_runtime()
        return [item for item in vision_models.catalog() if item["installed"]]

    def list_available_models(self):
        return [item["key"] for item in self.list_available_model_details()]

    def is_available(self):
        return bool(self.list_available_models())

    def unload(self):
        with self._lock:
            runtime = self._runtime
            self._key = self._runtime = None
            if runtime is not None:
                runtime.close()

    def _complete(self, payload):
        Llama, Qwen25VLChatHandler, _ = self.check_runtime()

        with self._lock:
            key = payload["model"]
            if self._key != key:
                weights, projector = vision_models.verified_pair(key)
                self.unload()
                handler = Qwen25VLChatHandler(
                    clip_model_path=str(projector), verbose=False
                )
                self._runtime = Llama(
                    model_path=str(weights),
                    chat_handler=handler,
                    n_ctx=8192,
                    n_gpu_layers=-1 if sys.platform == "darwin" else 0,
                    verbose=False,
                )
                self._key = key
            schema = payload["response_format"]["json_schema"]["schema"]
            return self._runtime.create_chat_completion(
                **{
                    **payload,
                    "response_format": {"type": "json_object", "schema": schema},
                }
            )
