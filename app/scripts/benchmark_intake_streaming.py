"""Synthetic, paid OpenAI streaming benchmark; never places calls or uses patient data.

Run explicitly: python -m app.scripts.benchmark_intake_streaming
Measures provider stream timing only, not speech generation or phone playback.
"""
import json
import time
from unittest.mock import patch

from langchain_core.utils.function_calling import convert_to_openai_tool
from openai import OpenAI

from app.agent.intake.prompts import build_system_prompt
from app.agent.intake.tools import TOOLS
from app.agent.shared.loader import set_reply_language
from app.config import settings


CASES = (
    ("en", "I had an accident."),
    ("hi", "मेरा पैर कल मुड़ गया और दर्द हो रहा है।"),
    ("or", "ମୋ ଗୋଡ଼ରେ ତିନି ଦିନ ହେଲା ଯନ୍ତ୍ରଣା ହେଉଛି।"),
)


def main() -> None:
    if not settings.OPENAI_API_KEY:
        print("OpenAI key missing; streaming benchmark not run.")
        return
    client = OpenAI(api_key=settings.OPENAI_API_KEY, timeout=15, max_retries=2)
    tools = [convert_to_openai_tool(tool) for tool in TOOLS]
    for lang, text in CASES:
        set_reply_language(lang)
        with patch("app.agent.intake.prompts.load_clinic", return_value={"doctor_name": "a fictional doctor"}), \
             patch("app.agent.intake.prompts.load_doctor_answers", return_value={}):
            prompt = build_system_prompt({"caller_type": "new"})
        start = time.perf_counter()
        first = ready = None
        arguments = {}
        try:
            with client.chat.completions.create(
                model=settings.OPENAI_MODEL,
                messages=[{"role": "system", "content": prompt}, {"role": "user", "content": text}],
                tools=tools,
                max_completion_tokens=400,
                stream=True,
            ) as stream:
                for chunk in stream:
                    for choice in chunk.choices:
                        delta = choice.delta
                        if first is None and (delta.content or delta.tool_calls):
                            first = time.perf_counter() - start
                        for call in delta.tool_calls or []:
                            if call.function and call.function.arguments:
                                arguments[call.index] = arguments.get(call.index, "") + call.function.arguments
                        if choice.finish_reason == "tool_calls":
                            ready = time.perf_counter() - start
            total = time.perf_counter() - start
            valid = all(isinstance(json.loads(value), dict) for value in arguments.values()) if arguments else False
            print(f"{lang}: first={first:.2f}s | tool_complete={ready:.2f}s | total={total:.2f}s | "
                  f"valid_tool_json={valid}" if first is not None and ready is not None
                  else f"{lang}: stream completed without a tool call in {total:.2f}s")
        except Exception as error:
            print(f"{lang}: failed ({type(error).__name__})")


if __name__ == "__main__":
    main()
