-- ============================================================================
-- PROYECTO MH (INTERNET MH) — ESQUEMA RELACIONAL BLINDADO (POSTGRESQL / SUPABASE)
-- Incluye: Soft Delete, ON DELETE RESTRICT, RLS estricto, vistas de adeudo
-- y bitácora de auditoría con reversión.
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- 1. ZONAS / ETIQUETAS DE COBERTURA
CREATE TABLE IF NOT EXISTS public.zones (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL UNIQUE,
    color_hex TEXT NOT NULL DEFAULT '#198754',
    description TEXT,
    deleted_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Zonas iniciales sugeridas para INTERNET MH
INSERT INTO public.zones (name, color_hex, description)
VALUES
    ('Villa de las Flores', '#0d6efd', 'Sector Villa de las Flores'),
    ('Rubén Jaramillo', '#198754', 'Sector Colonia Rubén Jaramillo'),
    ('Sin Zona Asignada', '#6c757d', 'ONUs recién detectadas pendientes de clasificar')
ON CONFLICT (name) DO NOTHING;

-- 2. SUSCRIPTORES / CLIENTES (Vinculados a la OLT y MikroTik)
CREATE TABLE IF NOT EXISTS public.subscribers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    onu_code TEXT NOT NULL UNIQUE,                 -- Ej: GPON0/1:1 o ID único de OLT
    olt_description TEXT NOT NULL DEFAULT '',      -- Nombre crudo leído de la OLT (ej. 123-Juan Perez)
    pppoe_username TEXT NULL,                      -- Usuario PPPoE en MikroTik
    full_name TEXT NOT NULL,                       -- Nombre limpio del cliente
    phone TEXT NULL,                               -- Teléfono de contacto del cliente
    address_notes TEXT NULL,                       -- Referencia de domicilio
    zone_id UUID NOT NULL REFERENCES public.zones(id) ON DELETE RESTRICT,
    billing_day SMALLINT NOT NULL DEFAULT 1 CHECK (billing_day BETWEEN 1 AND 31),
    monthly_fee NUMERIC(10, 2) NOT NULL DEFAULT 300.00 CHECK (monthly_fee >= 0),
    status TEXT NOT NULL DEFAULT 'ACTIVO' CHECK (status IN ('ACTIVO', 'SUSPENDIDO', 'BAJA')),
    deleted_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_subscribers_zone ON public.subscribers(zone_id) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_subscribers_billing_day ON public.subscribers(billing_day) WHERE deleted_at IS NULL;

-- 3. CONTROL DE PAGOS MENSUALES (Idempotente por cliente + mes YYYY-MM)
CREATE TABLE IF NOT EXISTS public.monthly_payments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subscriber_id UUID NOT NULL REFERENCES public.subscribers(id) ON DELETE RESTRICT,
    billing_month CHAR(7) NOT NULL CHECK (billing_month ~ '^\d{4}-(0[1-9]|1[0-2])$'),
    amount_due NUMERIC(10, 2) NOT NULL CHECK (amount_due >= 0),
    amount_paid NUMERIC(10, 2) NOT NULL DEFAULT 0.00 CHECK (amount_paid >= 0),
    is_paid BOOLEAN NOT NULL DEFAULT FALSE,
    payment_method TEXT NULL,                      -- Efectivo, Transferencia, Depósito
    notes TEXT NULL,
    paid_at TIMESTAMPTZ NULL,
    updated_by TEXT NOT NULL DEFAULT 'Sistema',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_subscriber_month UNIQUE (subscriber_id, billing_month)
);

CREATE INDEX IF NOT EXISTS idx_payments_month_status ON public.monthly_payments(billing_month, is_paid);

-- 4. GASTOS Y COSTOS OPERATIVOS (Enlaces troncales, material, otros)
CREATE TABLE IF NOT EXISTS public.expenses (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    billing_month CHAR(7) NOT NULL CHECK (billing_month ~ '^\d{4}-(0[1-9]|1[0-2])$'),
    category TEXT NOT NULL CHECK (category IN ('ENLACE_INTERNET', 'MATERIAL', 'MANTENIMIENTO', 'OTROS')),
    description TEXT NOT NULL,
    amount NUMERIC(10, 2) NOT NULL CHECK (amount > 0),
    expense_date DATE NOT NULL DEFAULT CURRENT_DATE,
    created_by TEXT NOT NULL DEFAULT 'Sistema',
    deleted_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_expenses_month ON public.expenses(billing_month) WHERE deleted_at IS NULL;

-- 5. CIERRE FINANCIERO AUTOMÁTICO EL DÍA 1 DE CADA MES
CREATE TABLE IF NOT EXISTS public.monthly_closures (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    billing_month CHAR(7) NOT NULL UNIQUE CHECK (billing_month ~ '^\d{4}-(0[1-9]|1[0-2])$'),
    total_active_subscribers INTEGER NOT NULL DEFAULT 0,
    paid_subscribers_count INTEGER NOT NULL DEFAULT 0,
    unpaid_subscribers_count INTEGER NOT NULL DEFAULT 0,
    delinquent_subscribers_count INTEGER NOT NULL DEFAULT 0,
    expected_income NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    collected_income NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    internet_links_cost NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    material_cost NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    other_expenses_cost NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    total_expenses NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    net_profit NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    closed_by TEXT NOT NULL DEFAULT 'APScheduler_Dia1',
    closed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 6. BITÁCORA INMUTABLE DE AUDITORÍA Y CONFIRMACIÓN HUMANA TELEGRAM
CREATE TABLE IF NOT EXISTS public.audit_logs (
    id BIGSERIAL PRIMARY KEY,
    revert_token UUID NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    actor_label TEXT NOT NULL,                     -- Papá, Osvaldo, Hermano
    actor_ip TEXT NULL,
    action_type TEXT NOT NULL,                     -- TOGGLE_PAYMENT, UPDATE_SUBSCRIBER, ADD_EXPENSE, REVERT
    target_table TEXT NOT NULL,
    target_id TEXT NOT NULL,
    summary_text TEXT NOT NULL,                    -- Texto legible enviado a Telegram
    old_value JSONB NULL,
    new_value JSONB NULL,
    telegram_status TEXT NOT NULL DEFAULT 'PENDIENTE' CHECK (telegram_status IN ('PENDIENTE', 'CONFIRMADO', 'REVERTIDO', 'ERROR_ENVIO')),
    reverted_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON public.audit_logs(created_at DESC);

-- 7. VISTA EN TIEMPO REAL: ADEUDOS ACUMULADOS POR CLIENTE
CREATE OR REPLACE VIEW public.v_subscriber_debt_summary AS
SELECT
    s.id AS subscriber_id,
    s.onu_code,
    s.full_name,
    s.phone,
    s.zone_id,
    z.name AS zone_name,
    z.color_hex AS zone_color,
    s.billing_day,
    s.monthly_fee,
    s.status,
    COALESCE(COUNT(mp.id) FILTER (WHERE mp.is_paid = FALSE), 0)::INTEGER AS unpaid_months_count,
    COALESCE(SUM(mp.amount_due - mp.amount_paid) FILTER (WHERE mp.is_paid = FALSE), 0.00)::NUMERIC(10, 2) AS total_debt_amount
FROM public.subscribers s
JOIN public.zones z ON z.id = s.zone_id
LEFT JOIN public.monthly_payments mp ON mp.subscriber_id = s.id
WHERE s.deleted_at IS NULL
GROUP BY s.id, z.name, z.color_hex;

-- ============================================================================
-- SEGURIDAD ESTRICTA (ROW LEVEL SECURITY):
-- Bloquea cualquier acceso público desde internet (anon/authenticated).
-- Solo la service_role_key privada del servidor RB5009 puede operar las tablas.
-- ============================================================================
ALTER TABLE public.zones ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.subscribers ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.monthly_payments ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.expenses ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.monthly_closures ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.audit_logs ENABLE ROW LEVEL SECURITY;
