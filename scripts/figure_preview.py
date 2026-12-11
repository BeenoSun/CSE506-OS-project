"""Compile a paper figure at its intended two-column width using the published PDFs."""
import shutil
import subprocess


def render_panel_preview(stage, panel_dir, panel_names, figure_number):
    for name in panel_names:
        shutil.copyfile(panel_dir / (name + ".pdf"), stage / (name + ".pdf"))
    block = f"figure{figure_number}-vertical.tex"
    shutil.copyfile(panel_dir / block, stage / block)
    driver = r"""\documentclass[10pt,twocolumn]{article}
\usepackage{graphicx}
\usepackage[active,tightpage,floats]{preview}
\setlength{\PreviewBorder}{0pt}
\setlength{\textwidth}{7in}
\newcommand{\PaperPanelDir}{.}
\begin{document}
\setcounter{figure}{FIGURE_COUNTER}
\input{FIGURE_BLOCK}
\end{document}
"""
    (stage / "preview-vertical.tex").write_text(
        driver.replace("FIGURE_COUNTER", str(figure_number - 1)).replace("FIGURE_BLOCK", block))
    run = subprocess.run(["pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error",
                          "preview-vertical.tex"], cwd=stage, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True)
    if run.returncode:
        raise RuntimeError(f"Figure {figure_number} LaTeX compilation failed\n"
                           + "\n".join(run.stdout.splitlines()[-15:]))
    subprocess.run(["pdftocairo", "-png", "-singlefile", "-r", "320", "preview-vertical.pdf",
                    "preview-vertical"], cwd=stage, check=True)
