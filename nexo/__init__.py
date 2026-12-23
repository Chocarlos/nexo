"""Paquete principal de Nexo, el agente local de programacion (antes `chatbot`)."""

# Fuente unica de verdad de la version; nexo.cli la lee de aqui y
# pyproject la valida contra esto en tests/test_version_single_source.py para
# evitar drift entre la version del paquete y la del CLI.
__version__ = "1.0.0"
