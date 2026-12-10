"""Store installment details for existing and newly imported transactions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        sa.DDL(r"""
        CREATE FUNCTION bill_transaction_installment(description text, amount numeric)
        RETURNS jsonb
        LANGUAGE plpgsql IMMUTABLE STRICT
        SET search_path = pg_catalog
        AS $function$
        DECLARE
            details text;
            counter text[];
            progress jsonb;
            entry_kind text;
            easy_payment_plan boolean;
        BEGIN
            IF amount = 0 THEN
                RETURN NULL;
            END IF;

            details := (regexp_match(description COLLATE "C", '\minstall?ments?\M(.*)', 'i'))[1];
            IF details IS NULL THEN
                -- NDB can concatenate the installment label and the merchant name.
                details := (regexp_match(
                    description COLLATE "C", '^\s*transaction\s+install?ment(?=[a-z])(.*)', 'i'
                ))[1];
            END IF;

            easy_payment_plan := details IS NULL;
            IF easy_payment_plan THEN
                details := (regexp_match(description COLLATE "C", '\mEPP\M(.*)', 'i'))[1];
            END IF;
            IF details IS NULL THEN
                RETURN NULL;
            END IF;

            counter := regexp_match(
                details COLLATE "C",
                '(?:^|[\s:(#])([0-9]{1,3})\s*(?:/|of)\s*([0-9]{1,3})[\s).]*$',
                'i'
            );
            IF counter IS NOT NULL AND counter[1]::integer BETWEEN 1 AND counter[2]::integer THEN
                progress := jsonb_build_object('current', counter[1]::integer, 'total', counter[2]::integer);
            END IF;

            -- Commercial Bank's EPP rows carry a counter, unlike bare merchant abbreviations.
            IF easy_payment_plan AND progress IS NULL THEN
                RETURN NULL;
            END IF;

            entry_kind := CASE
                WHEN amount < 0 THEN 'credits'
                WHEN details COLLATE "C" ~*
                    '^\s*(?:plan\s+)?(?:fees?|processing|handling|administration|administrative|interest)\M(?![\s-]+free\M)'
                    THEN 'fees'
                ELSE 'charges'
            END;
            RETURN jsonb_build_object('kind', entry_kind, 'progress', progress);
        END;
        $function$
    """)
    )
    op.add_column(
        "bill_transactions",
        sa.Column(
            "installment",
            postgresql.JSONB(),
            sa.Computed("bill_transaction_installment(description, amount)", persisted=True),
        ),
    )


def downgrade() -> None:
    op.drop_column("bill_transactions", "installment")
    op.execute("DROP FUNCTION bill_transaction_installment(text, numeric)")
