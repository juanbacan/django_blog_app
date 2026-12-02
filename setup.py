from pathlib import Path
import subprocess

from setuptools import setup, find_packages

def package_version():
    base_version = "0.1.36"
    root = Path(__file__).resolve().parent
    if not (root / ".git").exists():
        return base_version

    # pip compares distribution versions before replacing an installed Git build.
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", "HEAD"], cwd=root, text=True, timeout=10,
    ).strip()
    return f"{base_version}+g{commit}"



setup(
    name="django-blog-app",  # Nombre que tendrá en PyPI
    version=package_version(),         # Versión inicial (usa Semantic Versioning)
    packages=find_packages(),
    include_package_data=True,  # Incluye archivos declarados en MANIFEST.in
    install_requires=[
        "Django>=2.2",      
        "django-mptt",
        "django-resized",
        "django-tinymce==3.5.0",
        "django-social-share",
        "pillow",
    ],
    author="juanbacan",
    author_email="juan.ingaor@gmail.com",
    description="Una aplicación reusable de Django para crear un blog",
    long_description=open("README.md", encoding="utf-8").read(),
    long_description_content_type="text/markdown",
    url="https://github.com/juanbacan/django-blog-app",  # URL del repositorio (cuando esté en GitHub)
    classifiers=[
        "Framework :: Django",
        "Programming Language :: Python :: 3",
        "License :: OSI Approved :: MIT License",
    ],
)
