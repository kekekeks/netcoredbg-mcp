"""Debug session control tools."""

import asyncio
import logging
from collections.abc import Callable, Coroutine
from typing import Any

from mcp.server.fastmcp import Context, FastMCP

from ..launch_profiles import resolve_launch_environment
from ..mux import SessionOwnership
from ..response import build_error_response, build_response
from ..session import SessionManager
from ..utils.app_type import detect_app_type

logger = logging.getLogger(__name__)

# Timeout for individual MCP notification writes (prevents pipe deadlock through mux)
NOTIFY_TIMEOUT = 2.0


async def _safe_notify(coro: Any) -> bool:
    """Execute an MCP notification coroutine with timeout protection.

    Returns True if notification was sent, False if it failed or timed out.
    Prevents deadlock when MCP transport pipe buffer is full (e.g. through mux).
    """
    try:
        await asyncio.wait_for(coro, timeout=NOTIFY_TIMEOUT)
        return True
    except (asyncio.TimeoutError, Exception):
        return False


def register_debug_tools(
    mcp: FastMCP,
    session: SessionManager,
    ownership: SessionOwnership,
    notify_state_changed: Callable[[Any], Coroutine],
    check_session_access: Callable[[Any], str | None],
    execute_and_wait: Callable[..., Coroutine],
    resolve_project_root: Callable[..., Coroutine],
) -> None:
    """Register debug session control tools on the MCP server."""
    from mcp.types import ToolAnnotations

    @mcp.tool(annotations=ToolAnnotations(openWorldHint=False))
    async def start_debug(
        ctx: Context,
        program: str,
        cwd: str | None = None,
        args: list[str] | None = None,
        env: dict[str, str | None] | None = None,
        launch_profile: str | None = None,
        stop_at_entry: bool = False,
        pre_build: bool = True,
        build_project: str | None = None,
        build_configuration: str = "Debug",
        stealth_mode: bool = False,
    ) -> dict:
        """
        Start .NET debug session. Launches process under debugger.

        Auto-resolves .exe to .dll on .NET 6+ (WPF/WinForms) to dodge "deps.json conflict".
        Pre-builds by default; needs build_project. pre_build=False for prebuilt binaries.
        For running processes, use attach_debug.

        Args:
            program: .NET exe or DLL (auto-resolved).
            cwd: Working dir.
            args: CLI args.
            env: Env vars.
            launch_profile: Profile name.
            stop_at_entry: Stop at entry.
            pre_build: Build first (default True). Needs build_project.
            build_project: .csproj path.
            build_configuration: Debug/Release.
            stealth_mode: No foreground-stealing UI for GUI debugging.
        """
        try:
            access_error = check_session_access(ctx)
            if access_error:
                return build_error_response(access_error, state=session.state.state)

            # Resolve project root from MCP context (may update session)
            logger.debug("[start_debug] resolving project root...")
            await resolve_project_root(ctx, session)
            logger.debug(f"[start_debug] project root: {session.project_path}")
            launch_environment = resolve_launch_environment(
                project_root=session.project_path,
                launch_profile=launch_profile,
                explicit_env=env,
            )

            # Validate pre_build requires build_project
            if pre_build and not build_project:
                return build_error_response(
                    "pre_build=True requires build_project path to .csproj file. "
                    "Either provide build_project or set pre_build=False.",
                    state=session.state.state,
                )

            # Validate program path (security: prevent arbitrary execution)
            # If pre_build=True, don't require file to exist yet (build will create it)
            logger.debug(f"[start_debug] validating program: {program}")
            validated_program = session.validate_program(program, must_exist=not pre_build)
            logger.debug(f"[start_debug] program validated: {validated_program}")

            # Validate cwd if provided (for pre_build, cwd may not exist yet either)
            validated_cwd = cwd
            if cwd:
                logger.debug(f"[start_debug] validating cwd: {cwd}")
                validated_cwd = session.validate_path(cwd, must_exist=not pre_build)
                logger.debug(f"[start_debug] cwd validated: {validated_cwd}")

            # Validate build_project if provided (must exist for build to work)
            validated_build_project = None
            if build_project:
                logger.debug(f"[start_debug] validating build_project: {build_project}")
                validated_build_project = session.validate_path(build_project, must_exist=True)
                logger.debug(f"[start_debug] build_project validated: {validated_build_project}")

            # Progress callback to report to MCP client (timeout-protected)
            async def report_progress(progress: float, total: float, message: str) -> None:
                logger.info(f"[start_debug] progress {progress}/{total}: {message}")
                await _safe_notify(
                    ctx.report_progress(progress=progress, total=total, message=message)
                )

            # Build output streaming callback (timeout-protected)
            _notify_failed = False
            _line_count = 0
            max_build_lines = 500

            async def on_build_output(line: str, stream: str) -> None:
                nonlocal _notify_failed, _line_count
                if _notify_failed:
                    return
                _line_count += 1
                if _line_count <= max_build_lines:
                    coro = ctx.warning(line) if stream == "stderr" else ctx.info(line)
                    ok = await _safe_notify(coro)
                    if not ok:
                        _notify_failed = True
                        logger.warning(
                            "MCP notification timed out or failed, "
                            "suppressing further build output notifications"
                        )
                elif _line_count == max_build_lines + 1:
                    ok = await _safe_notify(
                        ctx.info(
                            f"... ({_line_count}+ build lines, showing first {max_build_lines})"
                        )
                    )
                    if not ok:
                        _notify_failed = True

            logger.info(f"[start_debug] launching: program={program}, pre_build={pre_build}")

            # No blanket timeout here — each phase has its own:
            # - Build: 300s (BuildSession._run_command)
            # - DAP init: 10s (_initialized_event.wait)
            # - Each DAP command: 30s (DAPClient.send_request)
            # - Each notification: 2s (_safe_notify)
            result = await session.launch(
                program=validated_program,
                cwd=validated_cwd,
                args=args,
                env=launch_environment.env,
                stop_at_entry=stop_at_entry,
                pre_build=pre_build,
                build_project=validated_build_project,
                build_configuration=build_configuration,
                stealth_mode=stealth_mode,
                progress_callback=report_progress,
                output_callback=on_build_output,
            )
            await notify_state_changed(ctx)

            # Detect application type for agent hints
            app_type = detect_app_type(validated_program)
            data = {**result, "app_type": app_type}
            if launch_environment.metadata is not None:
                data["launch_environment"] = launch_environment.metadata

            message = None
            if app_type == "gui":
                message = (
                    "GUI application detected. Let the window fully load before "
                    "setting breakpoints."
                )

            return build_response(
                data=data,
                state=session.state.state,
                message=message,
            )
        except Exception as e:
            return build_error_response(str(e), state=session.state.state)

    @mcp.tool(annotations=ToolAnnotations(openWorldHint=False))
    async def attach_debug(ctx: Context, process_id: int) -> dict:
        """
        Attach to running process. Prefer start_debug.

        LIMITATION: netcoredbg lacks justMyCode in attach (upstream, unfixable).
        Stack traces may be incomplete. Use only when process cannot be restarted.

        Args:
            process_id: PID of running .NET process.
        """
        try:
            access_error = check_session_access(ctx)
            if access_error:
                return build_error_response(access_error, state=session.state.state)

            result = await session.attach(process_id)
            return build_response(
                data=result,
                state=session.state.state,
                warning=(
                    "ATTACH MODE HAS LIMITED FUNCTIONALITY. "
                    "Stack traces may be incomplete due to netcoredbg limitation. "
                    "For reliable debugging, use start_debug instead."
                ),
            )
        except Exception as e:
            return build_error_response(str(e), state=session.state.state)

    @mcp.tool(annotations=ToolAnnotations(destructiveHint=True, openWorldHint=False))
    async def stop_debug(ctx: Context) -> dict:
        """
        Stop current debug session.
        """
        try:
            access_error = check_session_access(ctx)
            if access_error:
                return build_error_response(access_error, state=session.state.state)

            result = await session.stop()
            ownership.release()
            await notify_state_changed(ctx)
            return build_response(data=result, state=session.state.state)
        except Exception as e:
            return build_error_response(str(e), state=session.state.state)

    @mcp.tool(annotations=ToolAnnotations(openWorldHint=False))
    async def restart_debug(ctx: Context, rebuild: bool = True) -> dict:
        """
        Restart debug session. Stops, optionally rebuilds, relaunches.

        Args:
            rebuild: Rebuild before restart (default True).
        """
        try:
            access_error = check_session_access(ctx)
            if access_error:
                return build_error_response(access_error, state=session.state.state)

            msg = "Rebuilding and restarting..." if rebuild else "Restarting without rebuild..."
            await _safe_notify(ctx.report_progress(progress=0, total=100, message=msg))

            # Per-phase timeouts handle each step internally
            result = await session.restart(rebuild=rebuild)

            await _safe_notify(
                ctx.report_progress(progress=100, total=100, message="Debug session restarted")
            )

            await notify_state_changed(ctx)

            # Detect app type for hints
            program = result.get("program", "")
            app_type = detect_app_type(program) if program else None

            message = "Debug session restarted."
            if app_type == "gui":
                message += " GUI app detected — wait for window before setting breakpoints."

            return build_response(
                data={**result, "app_type": app_type},
                state=session.state.state,
                message=message,
            )
        except Exception as e:
            return build_error_response(str(e), state=session.state.state)

    @mcp.tool(annotations=ToolAnnotations(openWorldHint=False))
    async def continue_execution(ctx: Context, thread_id: int | None = None) -> dict:
        """
        Continue execution. Blocks until next stop or timeout.

        State: STOPPED required. Long-poll: waits for stopped event.
        While waiting, program RUNS — do NOT call get_variables/get_call_stack
        until returns state=stopped.
        """
        access_error = check_session_access(ctx)
        if access_error:
            return build_error_response(access_error, state=session.state.state)

        return await execute_and_wait(
            ctx, session.continue_execution(thread_id), "continue_execution"
        )

    @mcp.tool(annotations=ToolAnnotations(idempotentHint=True, openWorldHint=False))
    async def pause_execution(ctx: Context, thread_id: int | None = None) -> dict:
        """
        Pause execution.

        State: RUNNING required. Returns immediately (no block).
        Call get_call_stack after to inspect.
        """
        try:
            access_error = check_session_access(ctx)
            if access_error:
                return build_error_response(access_error, state=session.state.state)

            result = await session.pause(thread_id)
            await notify_state_changed(ctx)
            return build_response(
                data=result,
                state=session.state.state,
                next_actions=[
                    "get_call_stack",
                    "get_variables",
                    "evaluate_expression",
                    "step_over",
                    "step_into",
                    "step_out",
                    "continue_execution",
                ],
            )
        except Exception as e:
            return build_error_response(str(e), state=session.state.state)

    @mcp.tool(annotations=ToolAnnotations(openWorldHint=False))
    async def step_over(ctx: Context, thread_id: int | None = None) -> dict:
        """
        Step to next line. Blocks until complete.

        State: STOPPED required. Skips over function calls.
        """
        access_error = check_session_access(ctx)
        if access_error:
            return build_error_response(access_error, state=session.state.state)

        return await execute_and_wait(ctx, session.step_over(thread_id), "step_over")

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    async def get_step_in_targets(ctx: Context, frame_id: int | None = None) -> dict:
        """
        List step-in targets for current frame.

        State: STOPPED required. Call before step_into(target_id=N) when multiple calls per line.

        Args:
            frame_id: Stack frame (current if omitted).
        """
        try:
            access_error = check_session_access(ctx)
            if access_error:
                return build_error_response(access_error, state=session.state.state)

            targets = await session.get_step_in_targets(frame_id)
            return build_response(data={"targets": targets}, state=session.state.state)
        except Exception as e:
            return build_error_response(str(e), state=session.state.state)

    @mcp.tool(annotations=ToolAnnotations(openWorldHint=False))
    async def step_into(
        ctx: Context,
        thread_id: int | None = None,
        target_id: int | None = None,
    ) -> dict:
        """
        Step into next function call. Blocks until complete.

        State: STOPPED required.
        Multiple calls per line: get_step_in_targets first, pass target_id.
        After return, inside callee. step_out returns to caller.

        Args:
            thread_id: Current if omitted.
            target_id: From get_step_in_targets.
        """
        access_error = check_session_access(ctx)
        if access_error:
            return build_error_response(access_error, state=session.state.state)

        return await execute_and_wait(
            ctx, session.step_in(thread_id, target_id=target_id), "step_into"
        )

    @mcp.tool(annotations=ToolAnnotations(openWorldHint=False))
    async def step_out(ctx: Context, thread_id: int | None = None) -> dict:
        """
        Step out of current function. Blocks until complete.

        State: STOPPED required. Runs until function returns, stops at caller.
        """
        access_error = check_session_access(ctx)
        if access_error:
            return build_error_response(access_error, state=session.state.state)

        return await execute_and_wait(ctx, session.step_out(thread_id), "step_out")

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    async def get_debug_state() -> dict:
        """
        Get current debug session state.

        Returns state, threads, position, exception info. User cannot see — summarize.
        Check state BEFORE asking user to interact with GUI.
        If stopped, call continue_execution first.
        """
        try:
            return build_response(
                data=session.state.to_dict(),
                state=session.state.state,
            )
        except Exception as e:
            return build_error_response(str(e), state=session.state.state)

    @mcp.tool(annotations=ToolAnnotations(destructiveHint=True, openWorldHint=False))
    async def terminate_debug(ctx: Context) -> dict:
        """
        Gracefully terminate debugged program.

        Sends DAP terminate. Falls back to forced disconnect if unsupported.
        Use instead of stop_debug for clean exit.
        """
        try:
            access_error = check_session_access(ctx)
            if access_error:
                return build_error_response(access_error, state=session.state.state)

            # Check capability
            caps = session.client.capabilities
            if not caps.get("supportsTerminateRequest", False):
                await session.stop()
                return build_response(
                    data={"state": session.state.state.value},
                    state=session.state.state,
                    message="Adapter does not support terminate; used disconnect instead.",
                )

            session.prepare_for_execution()
            await session.client.terminate()
            snapshot = await session.wait_for_stopped(timeout=10.0)
            if snapshot.timed_out:
                return build_response(
                    data={"state": snapshot.state.value},
                    state=session.state.state,
                    message="Terminate sent but program did not exit within 10s.",
                )
            return build_response(
                data={"state": snapshot.state.value},
                state=session.state.state,
                message="Program terminated gracefully.",
            )
        except Exception as e:
            return build_error_response(str(e), state=session.state.state)
