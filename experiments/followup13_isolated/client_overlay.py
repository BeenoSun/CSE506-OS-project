"""Install isolated lifecycle registration in the private copy of the FU13 client."""
import ast
from pathlib import Path


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError("frozen native client source differs from the isolation overlay")
    return text.replace(old, new)


def published_function(path):
    module = ast.parse(path.read_text())
    function, = (item for item in module.body
                 if isinstance(item, ast.FunctionDef) and item.name == "publish_hook")
    return ast.dump(function)


def apply(tree):
    """Change one staged file, and check the copied state/notification logic."""
    scripts = Path(tree) / "scripts"
    if published_function(Path(__file__).with_name("scheduler_hook.py")) != published_function(
            scripts / "benchmark_e2e_policy.py"):
        raise ValueError("lifecycle publication diverges from the frozen native scheduler")
    path = scripts / "benchmark_client.py"
    text = path.read_text()
    text = replace_once(text, 'profile="legacy", catalog_path=None):',
                        'profile="legacy", catalog_path=None, isolated_hook=False):')
    original = '        command += ["-c", f"hooks.{event}='
    registration = '''        if isolated_hook:
            if profile != NATIVE_PROFILE:
                raise ValueError("isolated scheduler requires the native hook profile")
            handler = "exec " + shlex.join([str(SCRIPTS.parent / "build/isolated-hook-gate"), event,
                                            str(run_dir), str(SCRIPTS / "benchmark_client.py"),
                                            str(SCRIPTS / "scheduler_hook.py")])
'''
    text = replace_once(text, original, registration + original)
    original = '    command = command_for(codex, workspace, run_dir, endpoint,'
    predicate = '''    isolated_hook = (evaluation is not None and evaluation.policy == "B3"
                     and evaluation.runtime_socket is not None)
'''
    text = replace_once(text, original, predicate + original)
    text = replace_once(text, 'profile=profile, catalog_path=catalog_path)',
                        'profile=profile, catalog_path=catalog_path, isolated_hook=isolated_hook)')
    original = '            with (run_dir / "guard-state.json").open("x", encoding="utf-8") as guard:'
    # The original guard initializes its own state and keeps its ordinary output
    # and safety checks. It receives no scheduler socket or publication state.
    text = replace_once(text, original, '''            state_name = "scheduler-state.json" if isolated_hook else "guard-state.json"
            with (run_dir / state_name).open("x", encoding="utf-8") as guard:''')
    path.write_text(text)
