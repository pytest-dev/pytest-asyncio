# Configuration file for the Sphinx documentation builder.
#
# For the full list of built-in configuration values, see the documentation:
# https://www.sphinx-doc.org/en/master/usage/configuration.html

# -- Project information -----------------------------------------------------
# https://www.sphinx-doc.org/en/master/usage/configuration.html#project-information

import importlib.metadata
import os
import pathlib

project = "pytest-asyncio"
copyright = "2023, pytest-asyncio contributors"
author = "Tin Tvrtković"
release = importlib.metadata.version(project)

# -- General configuration ---------------------------------------------------
# https://www.sphinx-doc.org/en/master/usage/configuration.html#general-configuration

extensions = ["myst_parser", "sphinx_tabs.tabs", "sphinxcontrib.towncrier.ext"]
towncrier_draft_working_directory = pathlib.Path(__file__).parent.parent
myst_enable_extensions = ["alert", "colon_fence"]

templates_path = ["_templates"]
exclude_patterns = []


# -- Options for HTML output -------------------------------------------------
# https://www.sphinx-doc.org/en/master/usage/configuration.html#options-for-html-output

html_theme = "sphinx_rtd_theme"
html_static_path = []


is_release_on_rtd = (
    os.getenv("READTHEDOCS") == "True"
    and os.getenv("READTHEDOCS_VERSION_TYPE") == "tag"
)
if is_release_on_rtd:
    tags: set[str]
    tags.add("is_release")  # noqa: F821
