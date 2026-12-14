import re
import json
from loguru import logger
from aiogram import Router, F
from aiogram.types import CallbackQuery

from src.callback_data import ActionCallback
from src.infrastructure.container import get_container
from src.services.action_service import load_pending_action, execute_action, cancel_pending_action
from src.utils.ux import continue_in_same_message
from src.utils.html_cleaner import sanitize_html
from src.keyboards import get_confirmation_keyboard


async def _load_approval_queue(system_state_repo, batch_id: str) -> list[int]:
    raw_state = await system_state_repo.get_state(f"approval_queue:{batch_id}", "[]")
    try:
        data = json.loads(raw_state) if raw_state else []
    except json.JSONDecodeError:
        data = []
    return [int(x) for x in data if str(x).isdigit()]


async def _save_approval_queue(system_state_repo, batch_id: str, queue: list[int]) -> None:
    if queue:
        await system_state_repo.set_state(
            f"approval_queue:{batch_id}",
            json.dumps(queue, ensure_ascii=False),
        )
    else:
        await system_state_repo.set_state(f"approval_queue:{batch_id}", "")


def _format_preview_inline(preview: str) -> str:
    if not preview:
        return ""
    
    title = ""
    for line in preview.splitlines():
        if "draft" in line.lower() or "preview" in line.lower():
            continue
        m = re.match(r"^(?:📝|📌)\s*(?:<b>)?(?:Event|Title|Task)?\s*:?\s*(.+?)(?:</b>)?$", line)
        if m:
            title = m.group(1).strip()
            break

    time_range = ""
    time_match = re.search(r"🕒\s*(.+)", preview)
    if time_match:
        time_range = time_match.group(1).strip()
    else:
        start_match = re.search(r"⏰\s*Start:\s*(.+)", preview)
        if start_match:
            time_range = start_match.group(1).strip()
        else:
            date_match = re.search(r"📅\s*(.+)", preview)
            if date_match:
                time_range = date_match.group(1).strip()

    if title and time_range:
        return f"{title} at {time_range}"
    if title:
        return title
    return preview.splitlines()[0].strip()


def _build_status_line(tool_name: str, preview: str, action: str) -> str:
    label = _format_preview_inline(preview) or tool_name
    if action == "cancel":
        return f"❌ Cancelled: {label}"

    if "create" in tool_name:
        verb = "Created"
    elif "update" in tool_name or "batch" in tool_name or "shift" in tool_name:
        verb = "Updated"
    elif "delete" in tool_name or "forget" in tool_name:
        verb = "Deleted"
    else:
        verb = "Confirmed"

    return f"✅ {verb}: {label}"


def _append_status(base_text: str, status_line: str) -> str:
    if not base_text:
        return status_line
    return f"{base_text}\n{status_line}"


def _extract_status_lines(text: str) -> str:
    """Extract only ✅/❌ action status lines, discarding previews, ❓ prompts, and blank lines."""
    if not text:
        return ""
    lines = text.split('\n')
    status_lines = [
        line for line in lines
        if re.match(r'^[✅❌]\s+(?:Created|Updated|Deleted|Confirmed|Cancelled):', line.strip())
    ]
    return '\n'.join(status_lines)

router = Router()


@router.callback_query(ActionCallback.filter(F.action == "confirm"))
async def handle_action_confirm(
    callback: CallbackQuery,
    callback_data: ActionCallback
):
    container = get_container()
    pending_actions_repo = container.pending_actions_repo
    agent = container.core_agent

    action_id = callback_data.action_id

    pending_action = await load_pending_action(pending_actions_repo, action_id)
    if not pending_action:
        await callback.answer("⚠️ Action expired", show_alert=True)
        await callback.message.edit_reply_markup(reply_markup=None)
        return

    # Remove buttons
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("Accepted, processing...", show_alert=False)

    try:
        result = await execute_action(agent, pending_actions_repo, pending_action)
        tool_output = result.tool_output

        if len(tool_output) > 200 and "\n" in tool_output:
            summary_line = tool_output.split("\n")[0]
            tool_output = f"{summary_line}..."

        preview_text = pending_action.preview_text

        # Keep only accumulated ✅/❌ status lines — discard previews, ❓ prompts, blank lines
        current_html = callback.message.html_text or callback.message.text or ""
        base_text = _extract_status_lines(current_html)

        status_line = _build_status_line(result.tool_name, preview_text, "confirm")
        new_base_text = _append_status(base_text, status_line)

        system_injection = (
            f"SYSTEM_EVENT: User CONFIRMED action '{result.tool_name}'. "
            f"The following result is ALREADY displayed to the user: '{tool_output}'. "
            f"🛑 IMPORTANT: The user already sees the '✅ Success' message. "
            f"DO NOT start your response with '✅', 'Done', 'OK' or similar confirmations. "
            f"DO NOT repeat that the event was updated. "
            f"Start DIRECTLY with the next step, context, or question."
        )

        batch_id = pending_action.batch_id
        if batch_id:
            system_state_repo = container.system_state_repo
            state_key = f"approval_batch:{batch_id}"
            raw_state = await system_state_repo.get_state(state_key, "{}")
            try:
                state = json.loads(raw_state) if raw_state else {}
            except json.JSONDecodeError:
                state = {}

            approved = state.get("approved", [])
            approved.append({
                "id": pending_action.id,
                "tool": result.tool_name,
                "preview": pending_action.preview_text,
                "result": tool_output,
            })
            state["approved"] = approved
            state.setdefault("rejected", [])
            await system_state_repo.set_state(state_key, json.dumps(state, ensure_ascii=False))

            queue = await _load_approval_queue(system_state_repo, batch_id)
            next_action = None
            while queue and not next_action:
                next_id = queue.pop(0)
                next_action = await pending_actions_repo.get_action(next_id)

            await _save_approval_queue(system_state_repo, batch_id, queue)

            if next_action:
                next_text = (
                    f"{new_base_text}\n\n{sanitize_html(next_action.preview_text)}"
                    "\n\n❓ <b>Confirmation required:</b>"
                )
                await callback.message.edit_text(next_text, parse_mode="HTML")
                await callback.message.edit_reply_markup(
                    reply_markup=get_confirmation_keyboard(next_action.id)
                )
                return

            system_injection = (
                "SYSTEM_EVENT: Approval batch completed. "
                f"Approved: {state.get('approved', [])}. Rejected: {state.get('rejected', [])}. "
                "Continue the original task and reference this summary. "
                "Do NOT output an extra confirmation line like '✅ ... confirmed'. "
                "Do NOT re-attempt to schedule or modify any rejected items unless the user explicitly asks."
            )
            await system_state_repo.set_state(state_key, "")
            await continue_in_same_message(callback.message, new_base_text, system_injection)
        else:
            await continue_in_same_message(callback.message, new_base_text, system_injection)

    except Exception as e:
        logger.error(f"Execution error: {e}")
        current_html = callback.message.html_text or callback.message.text
        await callback.message.edit_text(f"{current_html}\n\n❌ <b>Error:</b> {e}")


@router.callback_query(ActionCallback.filter(F.action == "cancel"))
async def handle_action_cancel(
    callback: CallbackQuery,
    callback_data: ActionCallback
):
    container = get_container()
    pending_actions_repo = container.pending_actions_repo

    # Remove buttons to prevent duplicate taps
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    action_id = callback_data.action_id

    pending_action = await load_pending_action(pending_actions_repo, action_id)
    batch_id = pending_action.batch_id if pending_action else None
    cancel_result = await cancel_pending_action(pending_actions_repo, action_id)
    tool_name = cancel_result.tool_name
    preview_text = cancel_result.preview_text
    await callback.answer("Cancelled")

    # Keep only accumulated ✅/❌ status lines — discard previews, ❓ prompts, blank lines
    current_html = callback.message.html_text or callback.message.text or ""
    base_text = _extract_status_lines(current_html)

    status_line = _build_status_line(tool_name, preview_text, "cancel")
    new_base_text = _append_status(base_text, status_line)

    system_injection = (
        f"SYSTEM_EVENT: User CANCELLED action '{tool_name}'. "
        "Acknowledge the cancellation briefly. "
        "🛑 CRITICAL: Do NOT re-attempt to schedule, update, or modify this item. "
        "Do NOT propose alternative times or actions unless the user explicitly asked for it. "
        "If there are no other pending tasks from the user's original request, just ask what to do next."
    )

    if batch_id:
        system_state_repo = container.system_state_repo
        state_key = f"approval_batch:{batch_id}"
        raw_state = await system_state_repo.get_state(state_key, "{}")
        try:
            state = json.loads(raw_state) if raw_state else {}
        except json.JSONDecodeError:
            state = {}

        rejected = state.get("rejected", [])
        rejected.append({
            "id": action_id,
            "tool": tool_name,
            "preview": preview_text,
        })
        state["rejected"] = rejected
        state.setdefault("approved", [])
        await system_state_repo.set_state(state_key, json.dumps(state, ensure_ascii=False))

        queue = await _load_approval_queue(system_state_repo, batch_id)
        next_action = None
        while queue and not next_action:
            next_id = queue.pop(0)
            next_action = await pending_actions_repo.get_action(next_id)

        await _save_approval_queue(system_state_repo, batch_id, queue)

        if next_action:
            next_text = (
                f"{new_base_text}\n\n{sanitize_html(next_action.preview_text)}"
                "\n\n❓ <b>Confirmation required:</b>"
            )
            await callback.message.edit_text(next_text, parse_mode="HTML")
            await callback.message.edit_reply_markup(
                reply_markup=get_confirmation_keyboard(next_action.id)
            )
            return

        system_injection = (
            "SYSTEM_EVENT: Approval batch completed. "
            f"Approved: {state.get('approved', [])}. Rejected: {state.get('rejected', [])}. "
            "Continue the original task and reference this summary. "
            "Do NOT output an extra confirmation line like '✅ ... confirmed'. "
            "🛑 CRITICAL: Do NOT re-attempt to schedule, update, or modify any rejected items. "
            "Do NOT propose alternative times or actions for rejected items unless the user explicitly asked for it."
        )
        await system_state_repo.set_state(state_key, "")
        await continue_in_same_message(callback.message, new_base_text, system_injection)
    else:
        await continue_in_same_message(callback.message, new_base_text, system_injection)
