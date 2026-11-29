from odoo import SUPERUSER_ID, api


SOURCE = 'qing_account_reports'
TARGET = 'qing_account_reports_cn'
MOVED_MODELS = (
    'qing_balance_sheet', 'qing_balance_sheet_mapping', 'qing_balance_sheet_mapping_line',
    'qing_cash_flow_allocation', 'qing_cash_flow_calculator', 'qing_financial_report_scheme',
    'qing_profit_statement', 'qing_profit_statement_mapping', 'qing_profit_statement_mapping_line',
)

# The old XML names are stable identifiers of the existing accounting screens.
PUBLIC_XMLIDS = (
    'action_balance_sheet', 'action_balance_sheet_mapping', 'action_balance_sheet_workspace',
    'action_cash_flow_allocation', 'action_cash_flow_workspace', 'action_financial_report_scheme',
    'action_profit_statement', 'action_profit_statement_mapping', 'action_profit_statement_workspace',
    'menu_balance_sheet', 'menu_balance_sheet_mapping', 'menu_cash_flow', 'menu_cash_flow_allocation',
    'menu_financial_report_configuration', 'menu_financial_report_scheme',
    'menu_profit_statement', 'menu_profit_statement_mapping',
    'view_balance_sheet_form', 'view_balance_sheet_mapping_form', 'view_balance_sheet_mapping_list',
    'view_cash_flow_allocation_form', 'view_cash_flow_allocation_list',
    'view_financial_report_scheme_form', 'view_financial_report_scheme_list',
    'view_profit_statement_form', 'view_profit_statement_mapping_form', 'view_profit_statement_mapping_list',
)
ACCESS_XMLIDS = (
    'access_balance_sheet_manager', 'balance_sheet_company',
    'access_balance_mapping_manager', 'balance_mapping_company',
    'access_balance_mapping_line_manager', 'balance_mapping_line_company',
    'access_profit_statement_manager', 'profit_statement_company',
    'access_profit_mapping_manager', 'profit_mapping_company',
    'access_profit_mapping_line_manager', 'profit_mapping_line_company',
    'access_report_scheme_manager', 'report_scheme_company',
    'access_cash_flow_allocation_manager', 'cash_flow_allocation_company',
)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    Module = env['ir.module.module']
    regional = Module._get(TARGET)
    has_china = bool(env['res.company'].search_count([('qing_cn_fiscal_company', '=', True)]))
    if has_china and regional.state == 'uninstalled':
        regional.button_install()

    # Keep the existing records when the localization registers the same models.
    metadata_ids = ['model_' + name for name in MOVED_MODELS]
    prefixes = [
        pattern.format(name)
        for name in MOVED_MODELS
        for pattern in ('field_{}__', 'selection__{}__', 'constraint_{}_')
    ]
    cr.execute("""
        UPDATE ir_model_data
           SET module = %s
         WHERE module = %s
           AND (name = ANY(%s) OR EXISTS (
               SELECT FROM unnest(%s::varchar[]) prefix WHERE starts_with(name, prefix)
           ))
    """, (TARGET, SOURCE, list(PUBLIC_XMLIDS + ACCESS_XMLIDS) + metadata_ids, prefixes))
    cr.execute("""
        UPDATE ir_model_constraint
           SET module = %s
         WHERE module = %s
           AND model IN (SELECT id FROM ir_model WHERE replace(model, '.', '_') = ANY(%s))
    """, (regional.id, Module._get(SOURCE).id, list(MOVED_MODELS)))

    cr.execute("""
        INSERT INTO ir_model_data (module, name, model, res_id, noupdate)
        SELECT %s, name, model, res_id, true
          FROM ir_model_data
         WHERE module = %s AND name = ANY(%s)
        ON CONFLICT (module, name) DO NOTHING
    """, (SOURCE, TARGET, list(PUBLIC_XMLIDS)))

    # Existing overseas databases used to get these menus with the common addon.
    if not has_china and regional.state not in ('installed', 'to install', 'to upgrade'):
        cr.execute("""
            UPDATE ir_ui_menu SET active = false
             WHERE id IN (SELECT res_id FROM ir_model_data
                           WHERE module = %s AND model = 'ir.ui.menu')
        """, (TARGET,))
    env['ir.model.data'].invalidate_model()
