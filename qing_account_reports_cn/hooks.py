def post_init_hook(env):
    env['qing.financial.report.scheme']._bootstrap_existing_companies()


def uninstall_hook(env):
    env.cr.execute("""
        DELETE FROM ir_model_data AS legacy
         USING ir_model_data AS regional
         WHERE legacy.module = 'qing_account_reports'
           AND regional.module = 'qing_account_reports_cn'
           AND legacy.name = regional.name
           AND legacy.model = regional.model
           AND legacy.res_id = regional.res_id
    """)
    env['ir.model.data'].invalidate_model()
