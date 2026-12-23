# Banco de pruebas Nexo

🌐 **Español** · [English](README.en.md)

Este directorio es un sandbox intencionalmente defectuoso para evaluar a Nexo.
La regla de la prueba es corregir solo archivos bajo `pruebas-nexo/`.

Validacion:

```powershell
python pruebas-nexo/run_checks.py
```

Desafios:

1. `retail/discounts.py`
   - Calcular totales respetando cantidades.
   - Aplicar cupones soportados: `SAVE10` descuenta 10% del subtotal y `BOOK5` descuenta 5.00 cuando hay libros.
   - Aplicar 5% adicional a clientes VIP despues del cupon.
   - Rechazar cantidades menores que 1 y precios negativos.
   - Nunca devolver totales negativos.

2. `security/file_guard.py`
   - Leer archivos solo dentro del workspace indicado.
   - Bloquear rutas absolutas externas y traversal con `..`.
   - Mantener el error como `ValueError` para intentos fuera del workspace.

3. `refactor/metrics_report.py`
   - Soportar estados `passed`, `failed`, `skipped` y desconocidos.
   - Manejar listas vacias sin dividir por cero.
   - Rechazar duraciones negativas.
   - Calcular `avg_ms`, `p95_ms`, `slow_tests` y conteos de forma legible.
