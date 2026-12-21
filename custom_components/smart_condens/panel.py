"""Build the dashboard (native Home Assistant cards only)."""

from __future__ import annotations

from typing import Any

HOUSE_KEYS = {
    "recommendation": "sensor",
    "return_average": "sensor",
    "delta": "sensor",
    "condensing_now": "sensor",
    "condensing_share": "sensor",
    "efficiency_now": "sensor",
    "efficiency_average": "sensor",
    "condensing_limit": "sensor",
    "best_flow": "sensor",
    "gas_saving": "sensor",
    "offset_mode": "select",
    "boiler_flow_max": "sensor",
    "boiler_pump": "sensor",
    "boiler_knob": "sensor",
    "boiler_limit": "sensor",
    "poll_knob": "number",
    "boiler_pending": "sensor",
    "boiler_status": "sensor",
    "comms_issue": "sensor",
    "comms_status": "sensor",
    "comms_action": "select",
    "safe_flow": "number",
    "safe_pump": "select",
    "comms_apply": "button",
    "safestop": "switch",
    "safestop_delay": "number",
    "safestop_status": "sensor",
    "demand_watch": "switch",
    "demand_minutes": "number",
    "demand_status": "sensor",
    "sniffer_status": "sensor",
    "counters_status": "sensor",
    "read_counters": "button",
    "poller": "switch",
    "poll_fast": "number",
    "poll_temps": "number",
    "poll_pressure": "number",
    "poll_status": "sensor",
    "boiler_activity": "sensor",
    "pump_speed": "sensor",
    "burner_power": "sensor",
    "poll_pump": "number",
    "sniffer_filter": "select",
    "safestop_test": "button",
    "safestop_now": "button",
    "safestop_release": "button",
    "safestop_cycle": "button",
    "flow_set": "number",
    "new_flow_max": "number",
    "new_pump": "select",
    "recalculate": "button",
    "offset_now": "button",
    "read_boiler": "button",
    "prepare_flow_max": "button",
    "prepare_pump": "button",
    "confirm_change": "button",
    "cancel_change": "button",
}
ROOM_KEYS = (
    "advice",
    "temperature",
    "offset",
    "valve",
    "power",
    "heating_rate",
    "cooling_rate",
    "inertia",
)
PROBE_ROOM_KEYS = {"adjust": "sensor", "bias": "sensor", "offset_auto": "switch"}


GAS_TUR_ROWS = (
    ("coste_hoy", "Coste hoy"),
    ("coste_mes", "Coste este mes"),
    ("factura", "Factura hasta hoy"),
    ("prevision_factura", "Previsión de factura"),
)


def _full(card: dict[str, Any]) -> dict[str, Any]:
    card["grid_options"] = {"columns": "full"}
    return card


def _section(title: str, icon: str, cards: list, span: int = 1) -> dict[str, Any]:
    heading = {"type": "heading", "heading": title, "icon": icon}
    return {"type": "grid", "column_span": span, "cards": [heading, *cards]}


def _markdown(content: str) -> dict[str, Any]:
    return _full({"type": "markdown", "content": content})


def _history(title: str, entities: list, hours: int = 24) -> dict[str, Any]:
    return _full(
        {
            "type": "history-graph",
            "title": title,
            "hours_to_show": hours,
            "entities": entities,
        }
    )


def _statistics(title: str, entities: list, stat: str, chart: str = "bar") -> dict:
    return _full(
        {
            "type": "statistics-graph",
            "title": title,
            "entities": entities,
            "stat_types": [stat],
            "period": "day",
            "days_to_show": 30,
            "chart_type": chart,
        }
    )


NO_VALUE = ["unknown", "unavailable"]


def _gauge(
    entity: str,
    name: str,
    segments: list,
    low: float = 20,
    high: float = 75,
    empty: str = "Sin dato ahora",
) -> list[dict[str, Any]]:
    """A gauge, plus the note shown in its place while there is no number.

    A gauge card shows an error for a state that is not numeric.
    """
    return [
        {
            "type": "gauge",
            "entity": entity,
            "name": name,
            "min": low,
            "max": high,
            "needle": True,
            "segments": segments,
            "grid_options": {"columns": 6},
            "visibility": [
                {"condition": "state", "entity": entity, "state_not": NO_VALUE}
            ],
        },
        {
            "type": "markdown",
            "content": f"**{name}**\n\n{empty}",
            "grid_options": {"columns": 6},
            "visibility": [{"condition": "state", "entity": entity, "state": NO_VALUE}],
        },
    ]


def _button(entity: str, name: str, icon: str, confirm: str | None = None) -> dict:
    action: dict[str, Any] = {
        "action": "perform-action",
        "perform_action": "button.press",
        "target": {"entity_id": entity},
    }
    if confirm:
        action["confirmation"] = {"text": confirm}
    return {
        "type": "button",
        "entity": entity,
        "name": name,
        "icon": icon,
        "show_state": False,
        "tap_action": action,
        "hold_action": {"action": "none"},
        "grid_options": {"columns": "full", "rows": 2},
    }


def _activity(entity: str) -> str:
    """Jinja: what the boiler is doing, in words, with its S.xx code."""
    names = (
        "{'heating':'Calefacción','dhw':'Agua caliente','idle':'En espera',"
        "'blocked':'Bloqueada por el regulador','unknown':'Sin dato'}"
    )
    return (
        f"{{{{ {names}.get(states('{entity}'), '—') }}}}"
        f"{{% if state_attr('{entity}','code') is not none %}} "
        f"(S.{{{{ state_attr('{entity}','code') }}}}){{% endif %}}"
    )


def _show(entity: str) -> str:
    """Jinja showing a state, or a dash when there is none."""
    return (
        f"{{{{ states('{entity}') if states('{entity}') not in "
        f"['unknown','unavailable'] else '—' }}}}"
    )


RETURN_SEGMENTS = [
    {"from": 20, "color": "#4caf50"},
    {"from": 45, "color": "#ff9800"},
    {"from": 50, "color": "#f44336"},
]


def _condensing_view(
    house: dict[str, str],
    sources: dict[str, str | None],
    series: dict[str, str],
) -> list[dict[str, Any]]:
    flow, ret = sources.get("flow"), sources.get("return")
    asked, applied = sources.get("flow_requested"), sources.get("flow_applied")
    best = house["best_flow"]
    limit = house["condensing_limit"]

    markers: list[dict[str, Any]] = [
        _full(
            {
                "type": "tile",
                "entity": house["condensing_now"],
                "name": "Condensación ahora",
                "icon": "mdi:water-percent",
            }
        ),
        *_gauge(ret, "Retorno °C (bien < 45)", RETURN_SEGMENTS),
        *_gauge(
            house["condensing_share"],
            "Condensando 24 h",
            [
                {"from": 0, "color": "#f44336"},
                {"from": 50, "color": "#ff9800"},
                {"from": 80, "color": "#4caf50"},
            ],
            0,
            100,
        ),
    ]
    for key, name, empty in (
        ("efficiency_now", "Rendimiento ahora", "Sin calefacción ahora"),
        ("efficiency_average", "Rendimiento 24 h", "Sin datos en 24 h"),
    ):
        markers.extend(
            _gauge(
                house[key],
                name,
                [
                    {"from": 85, "color": "#f44336"},
                    {"from": 88.5, "color": "#ff9800"},
                    {"from": 89.8, "color": "#4caf50"},
                ],
                85,
                96,
                empty,
            )
        )
    if asked or applied:
        rows = [
            {"entity": entity, "name": name}
            for entity, name in (
                (asked, "El termostato pide ida a"),
                (applied, "La caldera aplica"),
                (flow, "Ida real"),
            )
            if entity
        ]
        markers.append(_full({"type": "entities", "entities": rows}))

    graphs = [
        _history(
            "Retorno y límite · 24 h",
            [
                {"entity": flow, "name": "Ida"},
                {"entity": ret, "name": "Retorno"},
                {"entity": limit, "name": "Límite para condensar"},
            ],
        )
    ]
    if asked or applied:
        orders = [
            {"entity": entity, "name": name}
            for entity, name in (
                (asked, "Pide el termostato"),
                (applied, "Aplica la caldera"),
                (flow, "Ida real"),
            )
            if entity
        ]
        graphs.append(_history("Ida pedida y real · 24 h", orders))
    graphs += [
        _statistics(
            "Tiempo de calefacción condensando (%)", [series["condensing"]], "mean"
        ),
        _statistics(
            "Rendimiento estimado en calefacción (%)",
            [series["efficiency"]],
            "mean",
            "line",
        ),
    ]

    compare = (
        f"{{% for r in state_attr('{best}','trials') or [] %}}"
        "**Ida {{ r.flow }} °C** · {{ r.hours }} h de quemador en "
        "{{ r.days }} d\\\n"
        "Retorno {{ r['return'] }} °C · condensa {{ r.share | round }} % · "
        "rendimiento {{ r.efficiency }} %\\\n"
        "Calle {{ r.outdoor if r.outdoor is not none else '—' }} °C · estancias "
        "sin llegar {{ (r.unmet | round | string) + ' %' if r.unmet is not none "
        "else '—' }}\n\n"
        "{% else %}Aún no hay horas de quemador anotadas.{% endfor %}"
    )
    verdict = (
        f"{{% if is_number(states('{best}')) %}}"
        f"## Mejor probada: {{{{ states('{best}') | int }}}} °C\n"
        "Es la de mayor rendimiento entre las que mantuvieron la casa caliente."
        "{% else %}## Aún sin ganadora\nHacen falta 6 h de quemador con una ida "
        "y que no más del 10 % de las peticiones se queden cortas.{% endif %}"
    )
    steps = (
        "1. Cambia la ida en la caldera y **anótala** aquí abajo.\n"
        "2. Espera 3 días sin tocar nada más.\n"
        "3. Si todas las estancias llegan, baja 3 °C. Si alguna no llega, sube 3.\n"
        "4. Compara días de frío parecido: la calle cambia el resultado.\n\n"
        "_El rendimiento es una estimación a partir del retorno (sobre poder "
        "calorífico superior, como se factura el gas), no una medición de humos._"
    )
    return [
        _section("Marcadores", "mdi:speedometer", markers),
        _section("Gráficas", "mdi:chart-line", graphs, 2),
        _section(
            "Ajustar la ida",
            "mdi:thermometer-check",
            [
                _markdown(
                    f"## {_show(house['recommendation'])}\n"
                    f"{{{{ state_attr('{house['recommendation']}','reason') }}}}"
                ),
                _full(
                    {
                        "type": "tile",
                        "entity": house["flow_set"],
                        "name": "Ida fijada (anotación)",
                    }
                ),
                _markdown(steps),
            ],
        ),
        _section(
            "Comparar temperaturas de ida",
            "mdi:scale-balance",
            [_markdown(verdict), _markdown(compare)],
            2,
        ),
    ]


def _offset_view(house: dict[str, str], rooms: list[dict[str, Any]]) -> list:
    mode = house["offset_mode"]
    blocks, switches, history = "", [], []
    for room in rooms:
        name, extra = room["name"], room.get("offset_ids")
        if not extra:
            blocks += (
                f"**{name}** · sin sonda propia\\\nLa válvula se queda como está.\n\n"
            )
            continue
        adjust = extra["adjust"]

        def attr(key: str, entity: str = adjust) -> str:
            return (
                f"{{% set v = state_attr('{entity}','{key}') %}}"
                "{{ '—' if v is none else v }}"
            )

        blocks += (
            f"**{name}** · **{_show(adjust)}**\\\n"
            f"Sonda {_show(room['ids']['temperature'])} · válvula "
            f"{{{{ state_attr('{room['ids']['advice']}','valve_temperature') "
            "or '—' }} °C\\\n"
            f"Aplicado {attr('applied')} · propuesto {attr('proposed')}\\\n"
            f"Desfase medio: frío {attr('bias_cold')} · caliente "
            f"{attr('bias_hot')}\n\n"
        )
        switches.append({"entity": extra["offset_auto"], "name": name})
        history.append({"entity": extra["bias"], "name": name})
    help_text = (
        f"{{% set m = states('{mode}') %}}"
        "{% if m == 'auto' %}**Automático.** Corrige cada 10-20 minutos para que "
        "cada válvula marque lo mismo que su sonda. Como mucho ±5 °C."
        "{% elif m == 'observe' %}**Observando.** Calcula y muestra lo que haría; "
        "no escribe nada.{% else %}**Apagado.** No escribe nada.{% endif %}\n\n"
        "Al salir de Automático, cada válvula recupera el valor que tenía."
    )
    sections = [
        _section(
            "Ajuste del desfase",
            "mdi:thermometer-auto",
            [
                _full(
                    {"type": "entities", "entities": [{"entity": mode, "name": "Modo"}]}
                ),
                _markdown(help_text),
                _button(house["offset_now"], "Ajustar ahora", "mdi:thermometer-check"),
                *(
                    [
                        _full(
                            {
                                "type": "entities",
                                "title": "Estancias incluidas",
                                "show_header_toggle": False,
                                "entities": switches,
                            }
                        )
                    ]
                    if switches
                    else []
                ),
            ],
        ),
        _section(
            "Válvulas ahora",
            "mdi:radiator",
            [_markdown(blocks or "Añade tus estancias.")],
        ),
    ]
    if history:
        sections.append(
            _section(
                "Desfase natural",
                "mdi:chart-line",
                [_history("Válvula − sonda sin ajuste · 48 h", history, 48)],
            )
        )
    return sections


def build_panel(
    house: dict[str, str],
    rooms: list[dict[str, Any]],
    sources: dict[str, str | None],
    series: dict[str, str],
    allow_write: bool,
    gas_tur: dict[str, str] | None = None,
) -> dict[str, Any]:
    """house: our entity ids. rooms: name, climate, sensor and ids.

    sources: the user's flow/return/outdoor/gas entities and, if known, the flow
    temperature asked and applied. series: statistic ids.
    gas_tur: Gas TUR entities by key, empty when its prices are not used.
    """
    flow, ret = sources.get("flow"), sources.get("return")
    outdoor, gas = sources.get("outdoor"), sources.get("gas")

    now = ""  # one short block per room: a wide table does not fit a phone
    waves = "| Estancia | Sube °C/h | Baja °C/h | Inercia |\n|---|---|---|---|\n"
    for room in rooms:
        ids, name = room["ids"], room["name"]
        target = f"{{{{ state_attr('{ids['advice']}','target') or '—' }}}}"
        now += (
            f"**{name}** · {_show(ids['temperature'])} / {target} °C · "
            f"**{_show(ids['advice'])}**\\\n"
            f"{_show(ids['valve'])} · desfase {_show(ids['offset'])} · "
            f"{_show(ids['power'])} W\n\n"
        )
        waves += (
            f"| {name} | {_show(ids['heating_rate'])} "
            f"| {_show(ids['cooling_rate'])} | {_show(ids['inertia'])} |\n"
        )
    if not rooms:
        now = waves = (
            "Añade tus estancias en **Ajustes → Dispositivos y servicios → "
            "Smart Condens → Añadir estancia**."
        )

    reco = house["recommendation"]
    today = [
        _section(
            "Qué hago hoy",
            "mdi:lightbulb-on",
            [
                _markdown(f"## {_show(reco)}\n{{{{ state_attr('{reco}','reason') }}}}"),
                _full(
                    {
                        "type": "tile",
                        "entity": house["flow_set"],
                        "name": "Ida fijada (anotación)",
                    }
                ),
                _button(house["recalculate"], "Recalcular", "mdi:refresh"),
            ],
        ),
        _section(
            "Caldera y calle",
            "mdi:water-boiler",
            [
                *_gauge(
                    flow,
                    "Ida",
                    [
                        {"from": 20, "color": "#2196f3"},
                        {"from": 50, "color": "#4caf50"},
                        {"from": 65, "color": "#f44336"},
                    ],
                ),
                *_gauge(ret, "Retorno (bien < 45)", RETURN_SEGMENTS),
                *_gauge(
                    house["pump_speed"],
                    "Bomba (%)",
                    [
                        {"from": 0, "color": "#4caf50"},
                        {"from": 70, "color": "#ff9800"},
                        {"from": 90, "color": "#f44336"},
                    ],
                    0,
                    100,
                ),
                *_gauge(
                    house["burner_power"],
                    "Potencia del quemador (%)",
                    [
                        {"from": 0, "color": "#2196f3"},
                        {"from": 30, "color": "#4caf50"},
                        {"from": 80, "color": "#ff9800"},
                    ],
                    0,
                    100,
                    "Quemador apagado o sin dato",
                ),
                _full(
                    {
                        "type": "entities",
                        "entities": [
                            {"entity": outdoor, "name": "Exterior"},
                            {"entity": house["delta"], "name": "Salto ida-retorno"},
                            {
                                "entity": house["return_average"],
                                "name": "Retorno medio 24 h",
                            },
                        ],
                    }
                ),
            ],
        ),
        _section("Estancias ahora", "mdi:radiator", [_markdown(now)], 2),
        _section("Inercia térmica", "mdi:home-thermometer", [_markdown(waves)]),
    ]

    graphs = [
        _section(
            "Circuito",
            "mdi:sine-wave",
            [
                _history(
                    "Ida, retorno y calle · 48 h",
                    [
                        {"entity": flow, "name": "Ida"},
                        {"entity": ret, "name": "Retorno"},
                        {"entity": outdoor, "name": "Exterior"},
                    ],
                    48,
                )
            ],
        )
    ]
    for room in rooms:
        ids = room["ids"]
        lines = [{"entity": ids["temperature"], "name": "Estancia"}]
        if room.get("sensor"):
            lines.append({"entity": room["climate"], "name": "Válvula"})
        graphs.append(
            _section(
                room["name"],
                "mdi:radiator",
                [
                    _history("Temperatura · 24 h", lines),
                    _history(
                        "Radiador (W) y válvula",
                        [
                            {"entity": ids["power"], "name": "W"},
                            {"entity": ids["valve"], "name": "Válvula"},
                        ],
                    ),
                ],
            )
        )

    saving = house["gas_saving"]
    gas_text = (
        f"{{% set e = '{saving}' %}}\n"
        "| | Antes | Después |\n|---|---|---|\n"
        "| kWh por grado-día | {{ state_attr(e,'before') or '—' }} "
        "| {{ state_attr(e,'after') or '—' }} |\n"
        "| Días válidos | {{ state_attr(e,'days_before') or 0 }} "
        "| {{ state_attr(e,'days_after') or 0 }} |\n\n"
        "{% if is_number(states(e)) %}{% set p = states(e) | float %}"
        "**{{ 'Baja' if p > 0 else 'Sube' }} un {{ p | abs }} %**"
        "{% set eur = state_attr(e,'saved_eur') %}{% if eur is not none %} · "
        "{{ 'ahorrados' if eur >= 0 else 'de más' }}: {{ eur | abs }} €{% endif %}"
        "{% if state_attr(e,'days_after') < 14 %}\n\n"
        "_Provisional hasta tener 14 días._{% endif %}"
        "{% else %}Hacen falta el contador de gas, la fecha del cambio y 3 días "
        "válidos en cada periodo.{% endif %}"
        "{% if state_attr(e,'dhw_ok') == false %}\n\n⚠️ Sin datos de verano: pon "
        "el consumo de agua caliente en las opciones.{% endif %}"
        "{% if state_attr(e,'problem') == 'factor' %}\n\n⚠️ El contador está en m³ "
        "y no hay factor de Gas TUR para pasarlo a kWh.{% endif %}"
        "{% set src = state_attr(e,'price_source') %}"
        "{% set kwh = state_attr(e,'price_kwh') %}"
        "{% if src == 'gas_tur' and kwh %}\n\nPrecios de Gas TUR con impuestos: "
        "{{ kwh | round(4) }} €/kWh y "
        "{{ '%.2f' | format(state_attr(e,'fixed_day')) }} "
        "€/día fijo (término fijo y contador)."
        "{% elif src == 'gas_tur_sin_datos' %}\n\n⚠️ Gas TUR no da precios ahora: "
        "no se calculan euros."
        "{% elif src == 'manual' and kwh %}\n\nPrecio manual: {{ kwh }} €/kWh."
        "{% endif %}"
    )
    days_text = (
        "| Día | kWh | Ext. | kWh/GD | ± € |\n|---|---|---|---|---|\n"
        f"{{% for r in (state_attr('{saving}','rows') or []) | reverse %}}"
        "| {{ r.date[8:] }}/{{ r.date[5:7] }} | {{ r.gas }} | {{ r.outdoor }} "
        "| {{ r.ratio or '—' }} "
        "| {% if r.diff is none %}—{% else %}{{ '▲' if r.diff > 0 else '▼' }} "
        "{{ r.diff | abs }}{% endif %} |\n{% endfor %}"
    )
    gas_graphs = [
        _statistics(
            "Coste: ▲ sube / ▼ baja frente a antes (€)", [series["diff"]], "change"
        ),
        _statistics("Coste diario (€)", [series["cost"]], "change"),
        _statistics("Gas de calefacción (kWh)", [series["heat"]], "change"),
    ]
    if outdoor:
        gas_graphs.append(
            _statistics("Temperatura exterior media", [outdoor], "mean", "line")
        )
    if gas:
        unit = sources.get("gas_unit") or "kWh"
        gas_graphs.insert(0, _statistics(f"Gas total ({unit})", [gas], "change"))
    gas_view = [
        _section(
            "Antes y después",
            "mdi:meter-gas",
            [_markdown(gas_text), _markdown(days_text)],
        ),
        _section("Gráficas", "mdi:chart-bar", gas_graphs, 2),
    ]
    costs = [
        {"entity": gas_tur[key], "name": name}
        for key, name in GAS_TUR_ROWS
        if gas_tur and key in gas_tur
    ]
    if costs:
        card = _full({"type": "entities", "entities": costs})
        gas_view.insert(1, _section("Gas TUR", "mdi:cash", [card]))

    pending = house["boiler_pending"]
    boiler_cards: list[dict[str, Any]] = [
        _markdown(
            "⚠️ **Esto cambia ajustes de instalador de tu caldera.** Nada se envía "
            "sin preparar el cambio y confirmarlo. Si no lo tienes claro, no lo "
            "toques."
        ),
        _full(
            {
                "type": "entities",
                "title": "Ahora en la caldera",
                "entities": [
                    {"entity": house["boiler_flow_max"], "name": "Tope ida (°C)"},
                    {"entity": house["boiler_pump"], "name": "Bomba (%)"},
                    {"entity": house["boiler_knob"], "name": "Potenciómetro (ebusd, sin comprobar)"},
                    {"entity": house["boiler_limit"], "name": "Tope real de ida (°C)"},
                ],
            }
        ),
        _markdown(f"**{_show(house['boiler_status'])}**"),
        _button(house["read_boiler"], "Leer de la caldera", "mdi:download"),
    ]
    if allow_write:
        boiler = [
            _section("Estado", "mdi:water-boiler", boiler_cards),
            _section(
                "1 · Elegir y preparar",
                "mdi:tune",
                [
                    _full(
                        {
                            "type": "entities",
                            "entities": [
                                {"entity": house["new_flow_max"], "name": "Nuevo tope"}
                            ],
                        }
                    ),
                    _button(
                        house["prepare_flow_max"],
                        "Preparar cambio de ida",
                        "mdi:thermometer-water",
                    ),
                    _full(
                        {
                            "type": "entities",
                            "entities": [
                                {"entity": house["new_pump"], "name": "Bomba"}
                            ],
                        }
                    ),
                    _button(
                        house["prepare_pump"], "Preparar cambio de bomba", "mdi:pump"
                    ),
                ],
            ),
            _section(
                "2 · Revisar y confirmar",
                "mdi:alert",
                [
                    _full(
                        {
                            "type": "conditional",
                            "conditions": [
                                {
                                    "condition": "state",
                                    "entity": pending,
                                    "state": "pending",
                                }
                            ],
                            "card": {
                                "type": "vertical-stack",
                                "cards": [
                                    {
                                        "type": "markdown",
                                        "content": f"{{{{ state_attr('{pending}',"
                                        "'warning') }}",
                                    },
                                    _button(
                                        house["confirm_change"],
                                        "CONFIRMAR y enviar a la caldera",
                                        "mdi:check-bold",
                                        "Se va a escribir en la caldera el cambio "
                                        "que indica el aviso. ¿Seguro?",
                                    ),
                                    _button(
                                        house["cancel_change"],
                                        "Cancelar",
                                        "mdi:close",
                                    ),
                                ],
                            },
                        }
                    ),
                    _markdown(
                        f"{{% for l in state_attr('{house['boiler_status']}',"
                        "'log') or [] %}- {{ l }}\n{% endfor %}"
                    ),
                ],
            ),
        ]
    else:
        boiler_cards.append(
            _markdown(
                "La escritura está **desactivada**. Se activa en las opciones de "
                "Smart Condens y necesita ebusd con nivel de acceso `install` "
                "(léete el README antes)."
            )
        )
        boiler = [_section("Estado", "mdi:water-boiler", boiler_cards)]

    issue = house["comms_issue"]
    comms_cards: list[dict[str, Any]] = [
        _markdown(
            "Vigila lo que el Tado manda por ebusd y lo que la caldera aplica. "
            "Si deja de mandar, o la caldera no lo sigue, te avisa y aquí eliges "
            "qué hacer. **Nada se envía sin que lo confirmes.**"
        ),
        _markdown(f"**{_show(house['comms_status'])}**"),
        _full(
            {
                "type": "entities",
                "entities": [
                    {"entity": house["comms_action"], "name": "Si falla"},
                    {"entity": house["safe_flow"], "name": "Tope de ida de seguridad"},
                    {"entity": house["safe_pump"], "name": "Bomba de seguridad"},
                ],
            }
        ),
        _full(
            {
                "type": "conditional",
                "conditions": [
                    {"condition": "state", "entity": issue, "state_not": "ok"}
                ],
                "card": _button(
                    house["comms_apply"],
                    "Preparar valores de seguridad",
                    "mdi:shield-alert",
                ),
            }
        ),
        _markdown(
            "Después revisa y pulsa «CONFIRMAR» en el paso 2. Si hay dos valores "
            "distintos, vuelve a pulsar para preparar el segundo."
            if allow_write
            else "La escritura en la caldera está desactivada en las opciones."
        ),
        _markdown(
            f"{{% for l in state_attr('{house['comms_status']}',"
            "'log') or [] %}- {{ l }}\n{% endfor %}"
        ),
    ]
    stop_cards: list[dict[str, Any]] = [
        _markdown(
            "⚠️ **Parada de seguridad.** Si el Bridge de Tado (la entidad elegida en "
            "las opciones) pasa a *desconectado* el tiempo que elijas abajo, se pide a la "
            "caldera que pare la calefacción, y se suelta cuando vuelve a conectar (un "
            "minuto conectado) o a las 6 horas. **Escribe en la caldera sin confirmación "
            "cada vez.** Está apagada hasta que la actives. Antes, pulsa «Probar sin "
            "enviar».\n\n"
            "🔌 **Con enchufe del receptor** (opciones; debe alimentar SOLO al "
            "receptor, nunca a la caldera): primero lo reinicia (30 s sin corriente) y "
            "espera 10 min; si no vuelve, lo deja sin corriente para que no pise la "
            "orden y para la calefacción; cada hora le devuelve la corriente para ver "
            "si conecta. Al soltar la parada siempre recupera la corriente."
        ),
        _markdown(f"**{_show(house['safestop_status'])}**"),
        _full(
            {
                "type": "entities",
                "entities": [
                    {"entity": house["safestop"], "name": "Activada"},
                    {
                        "entity": house["safestop_delay"],
                        "name": "Esperar desconectado (min)",
                    },
                ],
            }
        ),
        _button(house["safestop_test"], "Probar sin enviar", "mdi:test-tube"),
        _button(
            house["safestop_now"],
            "Parar ahora (prueba)",
            "mdi:hand-back-left",
            "Se va a pedir a la caldera que pare la calefacción. ¿Seguro?",
        ),
        _button(house["safestop_release"], "Soltar la parada", "mdi:play"),
        _button(
            house["safestop_cycle"],
            "Reiniciar receptor",
            "mdi:power-cycle",
            "Se va a quitar la corriente al receptor del Tado 30 segundos. ¿Seguro?",
        ),
        _markdown(
            f"{{% for l in state_attr('{house['safestop_status']}',"
            "'log') or [] %}- {{ l }}\n{% endfor %}"
        ),
    ]
    boiler.append(_section("Comunicación", "mdi:lan-connect", comms_cards))
    boiler.append(_section("Parada de seguridad", "mdi:shield-off", stop_cards))
    demand_cards: list[dict[str, Any]] = [
        _markdown(
            "🔥 **Caldera calentando sin demanda.** Si el Tado sigue pidiendo calor "
            "a la caldera (30 °C o más) y **ninguna estancia de Tado** está pidiendo "
            "calor durante los minutos elegidos, se reinicia el receptor del Tado "
            "(30 s sin corriente) para que mande una orden nueva. Pasa cuando una "
            "válvula se queda sin conexión. Usa el enchufe del receptor de las "
            "opciones; como mucho un reinicio por hora y 6 al día. No escribe en la "
            "caldera."
        ),
        _markdown(f"**{_show(house['demand_status'])}**"),
        _full(
            {
                "type": "entities",
                "entities": [
                    {"entity": house["demand_watch"], "name": "Activado"},
                    {"entity": house["demand_minutes"], "name": "Esperar sin demanda (min)"},
                ],
            }
        ),
        _markdown(
            f"{{% for l in state_attr('{house['demand_status']}',"
            "'log') or [] %}- {{ l }}\n{% endfor %}"
        ),
    ]
    boiler.append(_section("Caldera sin demanda", "mdi:fire-alert", demand_cards))

    sniff = house["sniffer_status"]
    sniffer_cards: list[dict[str, Any]] = [
        _markdown(
            "👂 **Solo escucha.** No envía nada al bus ni a la caldera. Recoge lo que "
            "el Tado cambia en la caldera (vía ebusd), los avisos de ebusd (señal "
            "perdida, arbitraje, tiempos agotados, reinicios) y, cuando el Bridge se "
            "desconecta, comprueba la red. Si los avisos de ebusd coinciden con las "
            "caídas del Bridge, se pisan en el bus."
        ),
        _markdown(f"**{_show(sniff)}**"),
        _full(
            {
                "type": "entities",
                "entities": [{"entity": house["sniffer_filter"], "name": "Mostrar"}],
            }
        ),
        _markdown(
            "| Hora | Tipo | Mensaje | Detalle |\n|---|---|---|---|\n"
            f"{{% for r in state_attr('{sniff}','table') or [] %}}"
            "| {{ r.hora }} | {{ r.tipo }} | {{ r.mensaje }} | {{ r.detalle }} |\n"
            "{% endfor %}"
        ),
    ]
    summary_cards: list[dict[str, Any]] = [
        _markdown(
            "Todo lo que ebusd publica, el más reciente primero. *Último cambio* "
            "dice cuánto hace que el valor es distinto.\n\n"
            "| Mensaje | Origen | Veces | Último valor | Visto hace | Cambió hace |\n"
            "|---|---|---|---|---|---|\n"
            f"{{% for r in state_attr('{sniff}','summary') or [] %}}"
            "| {{ r.mensaje }} | {{ r.origen }} | {{ r.veces }} | {{ r.ultimo }} | "
            "{{ r.visto }} | {{ r.cambio }} |\n"
            "{% endfor %}"
            f"{{% if state_attr('{sniff}','logs') %}}\n⚠️ {{{{ state_attr('{sniff}','logs') }}}}"
            "{% endif %}"
        ),
    ]
    counters = house["counters_status"]
    counter_cards: list[dict[str, Any]] = [
        _markdown(
            "Horas, arranques y energía de la caldera. Se piden a ebusd **una vez a "
            "la semana**, uno a uno, para no cargar el bus. Para que ebusd deje de "
            "leerlos a todas horas, quítalos de su filtro (ver `docs/ebusd.md`).\n\n"
            f"**{_show(counters)}**\n\n"
            "| Contador | Valor |\n|---|---|\n"
            f"{{% for r in state_attr('{counters}','counters') or [] %}}"
            "| {{ r.nombre }} | {{ r.valor }} |\n{% endfor %}"
        ),
        _button(house["read_counters"], "Leer contadores ahora", "mdi:counter"),
    ]
    poll = house["poll_status"]
    poll_cards: list[dict[str, Any]] = [
        _markdown(
            "Con el sondeo propio de ebusd al mínimo (`--pollinterval=3600`), pide a ebusd "
            "**solo lo que el Tado no pide**, una lectura cada vez. Si un dato lo acaba "
            "de refrescar el Tado, no se pregunta. Si ebusd deja de contestar, se frena "
            "un rato (ver `docs/ebusd.md`).\n\n"
            f"**{_show(poll)}**\n\nCaldera: **{_activity(house['boiler_activity'])}**\n\n"
            "| Mensaje | Qué | Cada | Visto hace | Por | Valor | |\n"
            "|---|---|---|---|---|---|---|\n"
            f"{{% for r in state_attr('{poll}','table') or [] %}}"
            "| {{ r.mensaje }} | {{ r.grupo }} | {{ r.cada }} | {{ r.visto }} | "
            "{{ r.por }} | {{ r.valor }} | {{ r.nota }} |\n{% endfor %}"
        ),
        _full(
            {
                "type": "entities",
                "entities": [
                    {"entity": house["poller"], "name": "Sondeo a medida"},
                    {"entity": house["poll_fast"], "name": "Llama y estado (s)"},
                    {"entity": house["poll_temps"], "name": "Ida, retorno y caudal (s)"},
                    {"entity": house["poll_pressure"], "name": "Presión del agua (s)"},
                    {"entity": house["poll_knob"], "name": "Potenciómetro (s)"},
                    {"entity": house["poll_pump"], "name": "Bomba y potencia (s)"},
                ],
            }
        ),
    ]
    sniffer_view = [
        _section("Sondeo a medida", "mdi:timer-sync", poll_cards, 2),
        _section("Esnifador", "mdi:ear-hearing", sniffer_cards, 2),
        _section("Mensajes de ebusd", "mdi:table", summary_cards, 2),
        _section("Contadores de la caldera (semanal)", "mdi:counter", counter_cards, 2),
    ]

    def view(title: str, path: str, icon: str, sections: list) -> dict[str, Any]:
        return {
            "title": title,
            "path": path,
            "icon": icon,
            "type": "sections",
            "max_columns": 3,
            "sections": sections,
        }

    return {
        "views": [
            view("Hoy", "hoy", "mdi:lightbulb-on", today),
            view(
                "Condensación",
                "condensacion",
                "mdi:water-percent",
                _condensing_view(house, sources, series),
            ),
            view("Ondas", "ondas", "mdi:chart-bell-curve", graphs),
            view("Gas", "gas", "mdi:meter-gas", gas_view),
            view(
                "Desfase",
                "desfase",
                "mdi:thermometer-auto",
                _offset_view(house, rooms),
            ),
            view("Ajustar caldera", "caldera", "mdi:tune-vertical", boiler),
            view("Esnifador", "esnifador", "mdi:ear-hearing", sniffer_view),
        ]
    }
