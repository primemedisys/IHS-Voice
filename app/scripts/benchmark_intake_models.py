"""Small synthetic benchmark. Makes paid OpenAI requests; no patient data or calls.

Run explicitly: python -m app.scripts.benchmark_intake_models
This compares the Responses API for both models, not full phone-call latency.
It does not change the application model or contact the clinic database.
"""
import statistics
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
    ("hi", "मेरा पैर कल मुड़ गया, दर्द हो रहा है।"),
    ("or", "ମୋ ଗୋଡ଼ରେ ତିନି ଦିନ ହେଲା ଯନ୍ତ୍ରଣା ହେଉଛି।"),
)


def main() -> None:
    if not settings.OPENAI_API_KEY:
        print("OpenAI key missing; benchmark not run.")
        return
    client = OpenAI(api_key=settings.OPENAI_API_KEY, timeout=20, max_retries=0)
    tools = []
    for tool in TOOLS:
        spec = convert_to_openai_tool(tool)
        tools.append({"type": "function", **spec["function"]})

    for model in (settings.OPENAI_MODEL, "gpt-6.1-terra"):
        times = []
        for lang, text in CASES:
            set_reply_language(lang)
            with patch("app.agent.intake.prompts.load_clinic", return_value={"doctor_name": "a fictional doctor"}), \
                 patch("app.agent.intake.prompts.load_doctor_answers", return_value={}):
                prompt = build_system_prompt({"caller_type": "new"})
            started = time.perf_counter()
            try:
                result = client.responses.create(
                    model=model,
                    instructions=prompt,
                    input=[{"role": "user", "content": text}],
                    tools=tools,
                    reasoning={"effort": "none"},
                    max_output_tokens=400,
                )
                elapsed = time.perf_counter() - started
                times.append(elapsed)
                calls = [item for item in result.output if item.type == "function_call"]
                names = ",".join(call.name for call in calls) or "none"
                print(f"{model} {lang}: {elapsed:.2f}s | tools={names} | "
                      f"status={result.status} | tokens={result.usage.total_tokens}")
            except Exception as error:
                print(f"{model} {lang}: failed ({type(error).__name__})")
        if times:
            print(f"{model}: {len(times)}/{len(CASES)} completed, median={statistics.median(times):.2f}s")


if __name__ == "__main__":
    main()
