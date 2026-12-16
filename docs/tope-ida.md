# Tope de ida: d.71 y la pantalla de la caldera

En calderas Vaillant con regulador por eBUS (comprobado en `bai.0010011701`, HW 5502), la temperatura de ida es la **más baja** de tres:

| Quién | Qué es | ebusd | Se cambia desde |
|---|---|---|---|
| Regulador | Lo que pide según la demanda | `SetMode` | El regulador |
| d.71 | Tope del rango de la pantalla | `FlowsetHcMax` | Smart Condens, con confirmación |
| Pantalla | Temperatura de calefacción elegida a mano | `FlowSetPotmeter` (solo lectura) | Solo en la caldera |

Si la pantalla está por debajo de d.71, manda la pantalla y cambiar d.71 hacia arriba no hace nada. Smart Condens lo avisa en «Ahora en la caldera» y la curva por temperatura exterior no propone subir por encima.

## Dejar que mande d.71
1. Copia de seguridad de Home Assistant.
2. En «Ajustar caldera», preparar el **tope de ida (d.71)** al valor que quieres de tope y confirmar. Smart Condens relee la caldera para comprobarlo.
3. Después, en la **pantalla de la caldera**, subir la temperatura de calefacción al máximo. En este orden la ida no pasa nunca del tope.
4. «Leer de la caldera»: «Tope real de ida» debe ser el valor de d.71 y el aviso debe desaparecer.

Volver atrás: bajar la pantalla al valor anterior y, si se quiere, devolver d.71 a su valor.
