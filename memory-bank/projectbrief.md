# Project Brief — Proyecto MH (INTERNET MH)

## Objetivo
Evolucionar el monitor técnico existente (`isp-monitor`) hacia un sistema web integral accesible 24/7 desde cualquier dispositivo para administrar la operación técnica y financiera de **INTERNET MH**.

## Módulos Requeridos
1. **Seguridad y Acceso:** Login protegido con soporte multi-dispositivo simultáneo y alertas de confirmación humana por Telegram ante cualquier cambio administrativo.
2. **Dashboard Técnico OLT & MikroTik:** Nombre de ONU, estado Online/Offline, potencia óptica RX, tiempo PPPoE, filtro por etiquetas de zona y panel de salud en vivo (BD, OLT, MikroTik) con diagnóstico exacto de fallos.
3. **Dashboard de Clientes y Cobranza:** Sincronizado con los clientes de la OLT; ordenamiento por día de pago mensual, interruptor de Pagado / No pagado del mes y contador automático de meses de adeudo acumulado.
4. **Dashboard de Métricas y Finanzas:** Conteo de clientes al corriente, pendientes y con adeudo; ingresos estimados y reales; registro de costos (enlaces de internet para alimentar la línea, material de fibra/ONUs y otros gastos); cierre automático el día 1 de cada mes para medir ganancia o pérdida neta.
