# Tope de ida: d.71 y el ajuste de la caldera

La caldera calienta a la **más baja** de estas temperaturas: lo que pide el regulador (`SetMode`), d.71 (`FlowsetHcMax`, tope del rango de su ajuste de calefacción) y el propio ajuste de calefacción de la caldera.

Smart Condens **mide** el tope real: lo que la caldera aplica (`FlowTempDesired`) mientras el regulador pide más. Si ese tope medido está por debajo de d.71, avisa en «Ahora en la caldera»: hay otro límite en la caldera y cambiar d.71 hacia arriba no hace nada. La curva por temperatura exterior no propone por encima de él.

El registro `FlowSetPotmeter` se muestra «sin comprobar»: en una caldera real (`bai.0010011701`, HW 5502) daba 49,25 °C mientras aplicaba 55 °C, así que no se usa para decidir nada.

## Dejar que mande d.71
Solo si el tope medido está por debajo de d.71:
1. Copia de seguridad de Home Assistant.
2. Comprobar en el menú de diagnóstico de la caldera los valores de D.071 y del ajuste de calefacción.
3. Bajar d.71 al tope que quieres desde «Ajustar caldera» (preparar y confirmar; se relee).
4. Subir el ajuste de calefacción de la caldera al máximo.
5. Con el regulador pidiendo calor, «Tope real de ida» debe ser d.71 y el aviso debe desaparecer.
