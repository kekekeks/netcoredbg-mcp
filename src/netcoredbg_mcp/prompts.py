"""MCP prompts — inline skills for AI agent debugging."""

from mcp.server.fastmcp import FastMCP


def register_prompts(mcp: FastMCP) -> None:
    """Register MCP prompts on the server."""

    @mcp.prompt(
        name="debug",
        description="Main .NET debugger guide. Read first.",
    )
    def debug_guide() -> list[dict]:
        return [{"role": "user", "content": _DEBUG_GUIDE}]

    @mcp.prompt(
        name="debug-exception",
        description="Exception investigation protocol.",
    )
    def debug_exception() -> list[dict]:
        return [
            {"role": "user", "content": "Debugger stopped on exception."},
            {"role": "assistant", "content": "Investigating."},
            {"role": "user", "content": _DEBUG_EXCEPTION},
        ]

    @mcp.prompt(
        name="debug-mistakes",
        description="Debugging anti-patterns checklist.",
    )
    def debug_mistakes() -> list[dict]:
        return [{"role": "user", "content": _DEBUG_MISTAKES}]

    @mcp.prompt(
        name="investigate",
        description="Targeted plan for exception type or symptom.",
    )
    def investigate(symptom: str, app_type: str = "gui") -> list[dict]:
        plan = _build_investigation_plan(symptom, app_type)
        return [{"role": "user", "content": plan}]

    @mcp.prompt(
        name="debug-scenario",
        description="Step-by-step plan for given problem.",
    )
    def debug_scenario(
        problem: str,
        app_type: str = "gui",
        file_hint: str = "",
    ) -> list[dict]:
        plan = _build_scenario_plan(problem, app_type, file_hint)
        return [{"role": "user", "content": plan}]

    @mcp.prompt(
        name="dap-escape-hatch",
        description="Raw DAP commands fallback.",
    )
    def dap_escape_hatch() -> list[dict]:
        return [{"role": "user", "content": _DAP_ESCAPE_HATCH}]


# ═══════════════════════════════════════════════════════════════════════
# Prompt bodies
# ═══════════════════════════════════════════════════════════════════════

_DEBUG_GUIDE = """\
# .NET Debugger Guide

You drive debugger. User cannot see debug output, cannot interact with paused app, cannot read variables. All flows through you.

## State Machine

Every tool response carries `state` and `next_actions`. Respect them.

```
IDLE ──start_debug──> RUNNING ──breakpoint──> STOPPED ──continue──> RUNNING
  ^                      |          |             |
  |                      v          v             v
  +---stop_debug---  TERMINATED  TERMINATED   TERMINATED
```

Calling start_debug while debugging returns error. stop_debug first.

- **IDLE** — no session. Only start_debug, attach_debug.
- **RUNNING** — executing. Old variable refs INVALID. No get_variables.
- **STOPPED** — FROZEN. UI not painting. User cannot interact. Inspect then RESUME.
- **TERMINATED** — exited. Read output. stop_debug.

## Find Code First

Before breakpoints, locate code. Use external codebase search tools (Serena, LSP) when present — semantic search beats guessing. Then targeted breakpoint. Don't guess file or line.

## CRITICAL: Check State Before Asking User to Act

Before asking user to click/type/interact, call `get_debug_state()`. If STOPPED:
1. App FROZEN — user CANNOT interact
2. `continue_execution()` first
3. Then ask user

WRONG: "Click Save" while paused at breakpoint — user sees frozen window.
CORRECT: get_debug_state → STOPPED → continue_execution → RUNNING → "Click Save".

One tool call cheap. Frozen-app confusion costly.

## Execution Tools Block Automatically

continue_execution, step_over, step_into, step_out BLOCK until program stops again. One call = one answer. No polling.

If `timed_out=True`:
- Breakpoint NOT hit — path maybe unreached
- `get_output_tail()` — crashed or exited early?
- `list_breakpoints()` — verified?
- `add_function_breakpoint(function_name="...")` — catches all entries
- `configure_exceptions(filters=["all"])` — catch bypass exceptions

## Inspect-Resume Cycle

**Quick: `get_stop_context()` — one call = stack + variables + recent output.**
Manual steps only when targeting specific scopes or setting variables.

When stopped:
1. `get_call_stack()` — where? Response carries surrounding source.
2. `get_scopes(frame_id)` — scope refs
3. `get_variables(reference)` — values
3b. Deep inspection: `analyze_collection(ref)`, `summarize_object(ref, max_depth=2)`, `create_snapshot("name")`
4. Decide: step? continue? more breakpoints?
5. RESUME — always. Frozen app = broken UX.

## Evaluating While Running

RUNNING + need quick value, no stop:
```
quick_evaluate(expression="myVariable.Count")
```
Atomically pauses, evaluates, resumes. User sees no pause.

## Output Is Your Responsibility

User cannot see stdout/stderr. After significant execution:
- `get_output_tail(lines=30)` — errors, warnings, logs
- NEVER say "check console" or "look at output"
- Summarize what printed

## Clean Slate

Before new scenario:
1. `clear_breakpoints()` for each prior file
2. `configure_exceptions(filters=[])` — drop filters
3. `clear_trace_log()` — drop old traces

Leftover breakpoints cause UNEXPECTED STOPS. User reports "app freezes" — your old breakpoints. #1 multi-scenario confusion source.

## Process Management

- `cleanup_processes()` — view/kill tracked processes. Never taskkill.
- `restart_debug(rebuild=True)` — rebuild + relaunch after code changes.

## Tracepoints & Snapshots

Step-by-step too slow? Tracepoints:
1. `add_tracepoint(file, line, expression)` — logs expression each hit
2. `continue_execution()`
3. `get_trace_log()` — values in order

Snapshots compare state:
1. `create_snapshot("before")`
2. step or continue
3. `create_snapshot("after")`
4. `diff_snapshots("before", "after")`

step_into targeting:
1. `get_step_in_targets()` — funcs on current line
2. `step_into(target_id=N)`

## Edit-Rebuild-Retest

After fix:
1. continue_execution or stop_debug — unfreeze
2. Edit source (your normal tools)
3. `restart_debug(rebuild=True)` — rebuild + relaunch
4. Breakpoints PERSIST
5. Reproduce to verify

Clean slate:
1. stop_debug
2. Edit
3. `start_debug(..., pre_build=True)`

## Apply Code Changes at Runtime

STOPPED + EnC-capable netcoredbg → prefer `apply_code_change` for method-body fixes:

1. Locate source via your codebase tools
2. Confirm STOPPED with `get_debug_state()`
3. `apply_code_change(file="Relative/Path.cs", edits=[...])` with 1-based inclusive line ranges
4. Read result. On success, source + runtime body updated; session stays STOPPED
5. `continue_execution()` or step to verify

Requires `ncdbhook.dll` next to `netcoredbg.exe`. If missing EnC support reported, run `netcoredbg-mcp setup --enc`. Rude edits (new fields, signature change, generics change) cannot apply at runtime — use `restart_debug(rebuild=True)`.

## Multi-Threaded Debugging

Multi-thread app (UI + workers, ASP.NET):
1. `get_threads()` — all threads with names
2. `get_call_stack(thread_id=N)` — specific thread
3. Most tools default to `current_thread_id` (stop trigger)
4. Switch via explicit `thread_id` param

Patterns:
- UI frozen → background holds lock (pause → get_threads → inspect)
- Wrong thread stopped → `continue_execution(thread_id=current)` resumes only that
- Background crash → `get_exception_context` shows thrower

## Build Failures

start_debug or restart_debug fail on build:
1. Response carries error — READ IT
2. Fix code
3. Retry start_debug or restart_debug(rebuild=True)

Common: CS1002 (missing `;`), CS0103 (undefined name), CS0246 (missing using).

## Valid Actions by State

| State | Can do |
|-------|--------|
| IDLE | start_debug, attach_debug |
| RUNNING | pause_execution, get_output*, get_debug_state, add_breakpoint, stop_debug, quick_evaluate |
| STOPPED | get_call_stack, get_variables, get_scopes, evaluate_expression, step_*, continue_execution, set_variable, apply_code_change, stop_debug, add_tracepoint, create_snapshot, analyze_collection, summarize_object, get_step_in_targets |
| TERMINATED | get_output*, stop_debug, start_debug |

*get_output, get_output_tail, search_output: all non-IDLE states.

## Which Prompt

| Situation | Prompt |
|-----------|--------|
| First time | debug |
| Exception or crash | debug-exception |
| Known exception or symptom | investigate("NullReferenceException") |
| Specific problem | debug-scenario("button click fails") |
| Anti-pattern check | debug-mistakes |

## MCP Resources

Subscribe for live updates (no polling):
- debug://state — session state (JSON)
- debug://breakpoints — active breakpoints (JSON)
- debug://output — stdout/stderr (text)
- debug://threads — active threads (JSON, updates on stop)
"""


_DAP_ESCAPE_HATCH = """\
# DAP Escape Hatch

Use typed MCP tools first. When DAP command unwrapped, drop to DAP client: `send_request(command, args)` with DAP spec args.

## Unwrapped Commands

- `cancel` — cancel long-running request. `send_request("cancel", {"requestId": 12})`
- `restart` — restart debuggee. `send_request("restart", {"arguments": {}})`
- `restartFrame` — restart at stack frame. `send_request("restartFrame", {"frameId": 42})`
- `goto` — continue at target from `gotoTargets`. `send_request("goto", {"threadId": 1, "targetId": 7})`
- `gotoTargets` — list goto targets. `send_request("gotoTargets", {"source": {"path": "Program.cs"}, "line": 25})`
- `stepBack` — reverse step. `send_request("stepBack", {"threadId": 1})`
- `reverseContinue` — reverse continue. `send_request("reverseContinue", {"threadId": 1})`
- `terminateThreads` — kill threads. `send_request("terminateThreads", {"threadIds": [1, 2]})`
- `setInstructionBreakpoints` — instruction-address breakpoints. `send_request("setInstructionBreakpoints", {"breakpoints": []})`
- `source` — fetch source by `sourceReference`. `send_request("source", {"sourceReference": 7})`
- `completions` — expression completions. `send_request("completions", {"frameId": 42, "text": "obj.", "column": 5})`
- `setExpression` — assign value. `send_request("setExpression", {"expression": "counter", "value": "10"})`

Common command → add typed MCP wrapper. Escape hatch for rare or adapter-specific ops.
"""


_DEBUG_EXCEPTION = """\
## Exception Investigation Protocol

### Quick (preferred)
```
get_exception_context()
```
Returns exception + stack + locals + recent output in ONE call. Use first.

### Step 1: Exception Details
```
get_exception_info()
```
Type, message, inner exception.

### Step 2: Stack Trace
```
get_call_stack()
```
Throwing method, file/line, call chain. Response carries 5 lines source around crash.

### Step 3: Local State
```
get_scopes(frame_id=<from step 2>)
get_variables(variables_reference=<from scopes>)
```
Look: nulls, wrong types, out-of-range indices.

### Step 4: Recent Output
```
get_output_tail(lines=30)
```
Errors logged before exception, failed ops.

### Step 5: Report

- **What:** type + message
- **Where:** file, line, method
- **Why likely:** local variable state
- **Fix:** concrete code change

### Step 6: Decide
- `continue_execution()` — skip, see more
- `stop_debug()` — end, fix code
- `set_variable(...)` — modify + continue (test hypothesis)

### No Exception Caught
App crashes without stop:
```
configure_exceptions(filters=["all"])
restart_debug()
```
Breaks on ALL exceptions including caught. Reproduce → debugger stops at throw.

### Common .NET Exceptions

| Exception | Cause | Check |
|-----------|-------|-------|
| NullReferenceException | Uninitialized or missing | get_variables — find null |
| InvalidOperationException | Wrong state (modified collection, disposed) | Stack — what op attempted |
| ArgumentOutOfRangeException | Bad index/param | get_variables — index vs Count |
| ObjectDisposedException | Used after dispose | Stack — trace lifetime |
| TaskCanceledException | Timeout or cancel | CancellationToken state, timeouts |
"""


_DEBUG_MISTAKES = """\
# Debugging Anti-Patterns

## 1. Polling for state

WRONG:
```
continue_execution()
get_debug_state()
get_debug_state()
get_debug_state()
```

CORRECT:
```
continue_execution()   # BLOCKS until stopped
```

## 2. Stale variable refs

WRONG:
```
scopes = get_scopes(frame_id=1)
vars = get_variables(ref=42)
continue_execution()         # refs invalidated
get_variables(ref=42)        # garbage or error
```

CORRECT:
```
continue_execution()
new_scopes = get_scopes(frame_id=...)
get_variables(ref=new_scopes[0].ref)
```

## 3. "Check the console"

WRONG: "Check debug output for errors"

CORRECT:
```
output = get_output_tail(lines=30)
"App logged: 'Connection timeout after 30s'"
```

## 4. Leaving app frozen at breakpoint

WRONG:
```
get_call_stack()
get_variables(ref=...)
# ... thinking 30s while frozen ...
```

CORRECT:
```
get_call_stack()
get_variables(ref=...)
continue_execution()   # resume THEN think
```

## 5. Guessing instead of inspecting

WRONG: "Probably null because constructor didn't init"

CORRECT:
```
get_variables(ref=...)
"`customer` IS null. LoadCustomer() returned null because query found 0 rows for ID=42."
```

## 6. taskkill instead of process manager

WRONG: `taskkill /F /IM dotnet.exe` — kills ALL dotnet

CORRECT: `cleanup_processes(force=True)` — only our processes

## 7. Ignoring source context in response

WRONG:
```
continue_execution()
# Response has location + source_context — agent ignores, reads file
```

CORRECT:
```
continue_execution()
# Stopped at Service.cs:42, source_context already shows 5 lines
```

## 8. Asking user to interact with paused app

WRONG:
```
# App stopped at breakpoint (agent doesn't check)
"Click Save"
# User sees frozen window
```

CORRECT:
```
get_debug_state()        # STOPPED
continue_execution()     # resume
"Click Save"
```

Always check state before requesting user interaction.
"""

# ═══════════════════════════════════════════════════════════════════════
# Parameterized builders
# ═══════════════════════════════════════════════════════════════════════

_EXCEPTION_PLAYBOOKS: dict[str, str] = {
    "nullreferenceexception": """\
## NullReferenceException

#1 .NET exception. Something null that shouldn't be.

### Quick
```
get_exception_context()
```
Exception + stack + variables + recent output.

### Find null
```
get_scopes(frame_id=...)
get_variables(ref=...)    # scan locals for null
```

### Trace backwards
Set breakpoint at assignment point:
```
add_breakpoint(file="...", line=<assignment_line>)
restart_debug(rebuild=False)
```

### Common causes
- DB query empty (FirstOrDefault → null)
- DI not registered (service null)
- JSON deserialization missing property
- UI lookup missed (FindName null)
- Race: set after null check, before use

### Verify fix
```
set_variable(ref=..., name="suspect", value="new object()")
continue_execution()
```
""",
    "invalidoperationexception": """\
## InvalidOperationException

Called at wrong time or wrong state.

### Quick
```
get_exception_context()
```

### Read message — usually exact:
- "Collection was modified; enumeration operation may not proceed"
- "Sequence contains no elements"
- "Cannot access a disposed object"

### Common causes by message
- "Collection was modified" → iterating while mutating. `.ToList()` first.
- "Sequence contains no elements" → `.First()` on empty. Use `.FirstOrDefault()`.
- "disposed object" → resource used after scope. Check `using`/IDisposable.
- "not on UI thread" → cross-thread UI. `Dispatcher.Invoke`.
""",
    "taskcanceledexception": """\
## TaskCanceledException / OperationCanceledException

Async op cancelled — timeout or explicit cancel.

### Quick
```
get_exception_context()
```

### Inspect
```
get_variables(ref=...)
# CancellationToken.IsCancellationRequested
# HttpClient.Timeout
# Task.Delay with cancellation
```

### Common causes
- HttpClient timeout (default 100s) — slow or unreachable endpoint
- CancellationToken from request pipeline — user navigated away
- Task.WhenAny: timeout task won
- Disposed HttpClient / DbContext cancelling pending ops
""",
    "objectdisposedexception": """\
## ObjectDisposedException

Resource used after dispose.

### Quick
```
get_exception_context()
```

### Find dispose site
```
add_function_breakpoint(function_name="Dispose")
restart_debug(rebuild=False)
```
Inspect stack on hit — who disposed, when.

### Common causes
- DbContext in async closure: `using var db = ...; Task.Run(() => db.Query())`
- HttpClient disposed by DI while request in flight
- Timer callback hitting disposed resource
- WPF binding hitting disposed ViewModel
""",
    "deadlock": """\
## Deadlock

No response. No exception. UI frozen. No crash.

### Pause + inspect all threads
```
pause_execution()
get_threads()
get_call_stack(thread_id=<each>)
```

### Pattern
- Thread A waits on B (lock, Monitor.Enter, SemaphoreSlim)
- B waits on A
- OR Task waiting on UI thread (`.Result` / `.Wait()` in WPF)

### Classic WPF/Avalonia deadlock
```csharp
public void OnClick() {
    var result = GetDataAsync().Result;  // BLOCKS UI THREAD
}
```
Fix: `async void OnClick() { var result = await GetDataAsync(); }`

### Verify
```
restart_debug()
```
Reproduce. Response back → deadlock confirmed.
""",
    "crash": """\
## App Crash

Terminates unexpected.

### Catch everything
```
configure_exceptions(filters=["all"])
start_debug(program="...", build_project="...")
```

### Reproduce
Trigger crash path.

### On stop
```
get_exception_context()
```

### Deeper
```
get_variables(ref=...)
get_output_tail(lines=50)
```

### No exception caught
Native crash possible (access violation, stack overflow).
```
get_output()
# "Process terminated with exit code -1073741819" (access violation)
# "Stack overflow"
```
""",
    "performance": """\
## Performance Issue

Slow, laggy, high CPU/memory.

### Identify slow op
```
start_debug(program="...", build_project="...")
add_breakpoint(file="...", line=<before_slow_code>)
```

### Step + time
```
step_over()
# Which step_over takes noticeably longer? Bottleneck.
```

### Inspect bottleneck
```
get_variables(ref=...)
evaluate_expression("collection.Count")
evaluate_expression("query.ToQueryString()")
```

### Common causes
- N+1 DB queries (loop calling DB per item)
- Sync I/O on UI thread
- Large collection iteration without pagination
- MVVM PropertyChanged spam → unnecessary re-render
""",
}

_SYMPTOM_MAPPING: dict[str, str] = {
    "null": "nullreferenceexception",
    "nullreference": "nullreferenceexception",
    "nullreferenceexception": "nullreferenceexception",
    "object reference not set": "nullreferenceexception",
    "invalidoperation": "invalidoperationexception",
    "invalidoperationexception": "invalidoperationexception",
    "collection was modified": "invalidoperationexception",
    "sequence contains no elements": "invalidoperationexception",
    "disposed": "objectdisposedexception",
    "objectdisposed": "objectdisposedexception",
    "objectdisposedexception": "objectdisposedexception",
    "cancel": "taskcanceledexception",
    "timeout": "taskcanceledexception",
    "taskcanceled": "taskcanceledexception",
    "operationcanceled": "taskcanceledexception",
    "deadlock": "deadlock",
    "freeze": "deadlock",
    "hang": "deadlock",
    "not responding": "deadlock",
    "crash": "crash",
    "terminated": "crash",
    "exit code": "crash",
    "access violation": "crash",
    "slow": "performance",
    "performance": "performance",
    "lag": "performance",
    "high cpu": "performance",
    "memory": "performance",
    "argumentnull": "nullreferenceexception",
    "argumentnullexception": "nullreferenceexception",
    "filenotfound": "crash",
    "directorynotfound": "crash",
    "ioexception": "crash",
    "stackoverflow": "crash",
    "stackoverflowexception": "crash",
    "httprequest": "taskcanceledexception",
    "httprequestexception": "taskcanceledexception",
    "network": "taskcanceledexception",
    "connection refused": "taskcanceledexception",
    "json": "invalidoperationexception",
    "jsonexception": "invalidoperationexception",
    "deserialization": "invalidoperationexception",
    "format": "invalidoperationexception",
    "formatexception": "invalidoperationexception",
    "parse error": "invalidoperationexception",
    "sqlexception": "invalidoperationexception",
    "database": "invalidoperationexception",
    "dbupdate": "invalidoperationexception",
}


def _build_investigation_plan(symptom: str, app_type: str) -> str:
    """Build targeted plan from symptom."""
    symptom_lower = symptom.lower().strip()

    playbook_key = None
    for keyword, key in _SYMPTOM_MAPPING.items():
        if keyword in symptom_lower:
            playbook_key = key
            break

    gui_note = (
        "**GUI reminder:** app UI frozen while STOPPED. Resume to interact. "
        "User or external trigger must drive UI input.\n\n"
        if app_type == "gui"
        else ""
    )

    if playbook_key and playbook_key in _EXCEPTION_PLAYBOOKS:
        playbook = _EXCEPTION_PLAYBOOKS[playbook_key]
        header = f"# Investigation: {symptom}\n\nApp type: {app_type}\n\n{gui_note}"
        return header + playbook

    return f"""\
# Investigation: {symptom}

App type: {app_type}

{gui_note}No specific playbook. General approach:

## Step 1: Reproduce
```
start_debug(program="...", build_project="...")
configure_exceptions(filters=["all"])
```

## Step 2: Trigger
Drive the path. GUI app: user or external means triggers interaction.

## Step 3: On stop (breakpoint or exception)
```
get_exception_info()      # if exception
get_call_stack()
get_variables(ref=...)
get_output_tail(lines=30)
```

## Step 4: Narrow
- Known file: `add_breakpoint(file="...", line=...)`
- Known method: `add_function_breakpoint(function_name="...")`
- Catch bypass: `configure_exceptions(filters=["all"])`

## Step 5: Step
```
step_over()
step_into()
step_out()
```
"""


def _build_scenario_plan(problem: str, app_type: str, file_hint: str) -> str:
    """Build step plan for given problem."""
    steps = [f"# Debug Plan: {problem}\n"]

    if app_type == "gui":
        steps.append(
            "**GUI app** — set breakpoints AFTER window loads. "
            "App frozen while STOPPED; user or external means triggers UI input.\n"
        )
    else:
        steps.append("**Console app** — breakpoints before or after launch.\n")

    steps.append("## Step 1: Start session")
    steps.append("```")
    steps.append(
        'start_debug(program="bin/Debug/<framework>/App.dll", build_project="App.csproj", pre_build=True)'
    )
    steps.append("```\n")

    steps.append("## Step 2: Set breakpoints")
    if app_type == "gui":
        steps.append("Wait until window visible before placing breakpoints.")
    if file_hint:
        steps.append(f'```\nadd_breakpoint(file="{file_hint}", line=<suspected_line>)\n```\n')
    else:
        steps.append("```")
        steps.append("# Known method:")
        steps.append('add_function_breakpoint(function_name="<MethodName>")')
        steps.append("# Known file + line:")
        steps.append('add_breakpoint(file="<file.cs>", line=<N>)')
        steps.append("```\n")

    if app_type == "gui":
        steps.append("## Step 3: Trigger path")
        steps.append("User clicks/types in the live window to reach breakpoint.\n")
        next_step = 4
    else:
        steps.append("## Step 3: Run to breakpoint")
        steps.append("```\ncontinue_execution()\n```\n")
        next_step = 4

    steps.append(f"## Step {next_step}: Inspect")
    steps.append("```")
    steps.append("get_call_stack()")
    steps.append("get_scopes(frame_id=...)")
    steps.append("get_variables(ref=...)")
    steps.append("get_output_tail(lines=20)")
    steps.append("```\n")

    steps.append(f"## Step {next_step + 1}: Iterate")
    steps.append("```")
    steps.append("step_over()")
    steps.append("step_into()")
    steps.append("continue_execution()")
    steps.append("```\n")

    steps.append(f"## Step {next_step + 2}: Clean up")
    steps.append("```")
    steps.append("stop_debug()")
    steps.append("```")

    return "\n".join(steps)
