from setuptools import find_namespace_packages, setup

setup(
    name="cli-anything-simpllis",
    version="1.0.0",
    description="Simpllis ERP CLI (service orders, sales) via CLI-Anything — no public API needed",
    long_description=open("README.md", encoding="utf-8").read(),
    long_description_content_type="text/markdown",
    author="CLI-Anything Community",
    url="https://github.com/HKUDS/CLI-Anything",
    packages=find_namespace_packages(include=["cli_anything.*"]),
    entry_points={
        "console_scripts": [
            "cli-anything-simpllis=cli_anything.simpllis.simpllis_cli:main",
        ],
    },
    package_data={
        "cli_anything.simpllis": ["skills/*.md", "endpoints.json"],
    },
    install_requires=[
        "click>=8.0",
        "httpx>=0.25",
        "prompt_toolkit>=3.0",
        "tzdata>=2023.3",
    ],
    extras_require={
        "browser": ["playwright>=1.40"],
        "dev": ["pytest>=7.0"],
    },
    python_requires=">=3.10",
    keywords="simpllis erp ordem-de-servico cli-anything",
    license="Apache-2.0",
)
