# CLAUDE.md — Smart Condens

## Qué es
Integración pública de Home Assistant (`custom_components/smart_condens`): análisis de calefacción por estancia, gas antes/después, dos ajustes de caldera por ebusd con confirmación y ajuste del desfase de las válvulas.

## Por dónde empezar
1. `docs/STATUS.md`.
2. Solo el módulo afectado: `calc.py` (cálculos puros), `manager.py` (lecturas y estadísticas), `boiler.py` (escritura segura), `offsets.py` (desfase de válvulas), `detect.py` (asistente), `gastur.py` (precios de Gas TUR), `panel.py` (panel).

## Reglas
- Público y anónimo; autor manu8613. Ni entidades, ni IPs, ni nombres reales.
- Cambios en rama y por PR. Nada de merge sin autorización.
- `boiler.py`: nunca escribir sin preparar + confirmar de un administrador; releer siempre. Única excepción, autorizada por el propietario el 11/12/2026: `safestop.py` (parada de seguridad si el Bridge de Tado sigue desconectado el tiempo elegido), apagada por defecto, que solo cambia el campo `disablehc` de `SetMode` y comprueba con relectura. No añadir parámetros sin comprobar su definición en ebusd-configuration.
- `offsets.py`: solo escribe en modo Automático, con límites, y devuelve el valor original al parar.
- Pruebas: `pip install -r requirements_test.txt && pytest -q`.
- Al terminar: bloque CIERRE y actualizar `docs/STATUS.md`.
