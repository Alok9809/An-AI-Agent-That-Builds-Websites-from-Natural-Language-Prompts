import asyncio
import logging
from typing import Any, Dict, List, Optional, Tuple

from app.services.ai_provider import get_ai_provider
from app.services.architecture_planner import build_deterministic_architecture_plan, plan_architecture_async
from app.services.code_generator import generate_project_staged_async, synthesize_project_from_spec
from app.services.modification_engine import _apply_structural_modification, modify_project_files_async
from app.services.prompt_analyzer import analyze_prompt_requirements, analyze_prompt_requirements_async

logger = logging.getLogger("forma.project_generator")


def detect_domain(prompt: str) -> Dict[str, Any]:
    """
    Extracts structured domain, brand, palette, and architecture metadata
    from the natural-language prompt via the requirement analyzer.
    """
    spec = analyze_prompt_requirements(prompt)
    palette = spec.get("color_palette") or {}
    slug = spec.get("slug") or "forma-app"

    return {
        "domain": spec.get("application_category", slug),
        "brand_name": spec.get("brand_name", "FORMA App"),
        "slug": slug,
        "primary_color": palette.get("primary", "#3867FF"),
        "secondary_color": palette.get("secondary", "#06B6D4"),
        "bg_color": palette.get("background", "#080B14"),
        "card_bg": palette.get("card", "#111A30"),
        "color_palette": palette,
        "specification": spec,
        "prompt": prompt,
    }


def generate_multi_file_project(
    prompt: str, domain_info: Optional[Dict[str, Any]] = None
) -> Dict[str, str]:
    """
    Synchronous compatibility wrapper.
    Runs the full async LLM-first pipeline (analyze -> plan -> generate -> validate/repair)
    when an LLM is configured and no event loop is running; falls back cleanly otherwise.
    """
    provider = get_ai_provider()
    if provider.is_llm:
        try:
            asyncio.get_running_loop()
            logger.warning("generate_multi_file_project() called inside running loop; prefer generate_project_staged_async().")
        except RuntimeError:
            async def _run_full():
                spec = await analyze_prompt_requirements_async(prompt, provider=provider)
                plan = await plan_architecture_async(spec, provider=provider)
                out = await generate_project_staged_async(prompt, spec, plan, provider=provider)
                return out["files"]
            return asyncio.run(_run_full())

    spec = (domain_info or {}).get("specification") or analyze_prompt_requirements(prompt)
    if domain_info and domain_info.get("color_palette"):
        spec["color_palette"] = {**(spec.get("color_palette") or {}), **domain_info["color_palette"]}
    plan = build_deterministic_architecture_plan(spec)
    return synthesize_project_from_spec(spec, plan)


def modify_project_files(
    files: Dict[str, str], instruction: str, spec: Optional[Dict[str, Any]] = None
) -> Tuple[Dict[str, str], List[str]]:
    """
    Synchronous modification wrapper; invokes async LLM modification engine when available
    outside an active event loop.
    """
    provider = get_ai_provider()
    if provider.is_llm:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            updated, mod_paths, _ = asyncio.run(
                modify_project_files_async(files=files, instruction=instruction, spec=spec, provider=provider)
            )
            return updated, mod_paths

    updated, modified_paths, _summary = _apply_structural_modification(
        files=files, instruction=instruction, spec=spec
    )
    return updated, modified_paths
