"""Install the isolated post-exit accounting in the disposable FU13 checkout."""
from pathlib import Path
from shutil import copyfile


def apply(tree):
    scripts = Path(tree) / "scripts"
    copyfile(Path(__file__).with_name("isolated_account.py"), scripts / "isolated_account.py")
    target = scripts / "overhead_measurement.py"
    source = target.read_text()
    start = source.index("        hooks = []\n")
    end = source.index("        return dict(cgroup_before=", start)
    source = (source[:start]
              + "        from isolated_account import measure_helpers\n"
                "        measured, validation = measure_helpers(self, slots, arm, self.first, last)\n"
              + source[end:])
    old = 'excluded_services=True, hooks=measured,'
    if source.count(old) != 1 or source.count('"cse506-fu13-"') != 1:
        raise ValueError("unexpected frozen FU13 measurement source")
    target.write_text(source.replace(old, old + " validation=validation,")
                      .replace('"cse506-fu13-"', '"cse506-fu13-isolated-"'))
