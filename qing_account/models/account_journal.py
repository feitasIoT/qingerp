from collections import defaultdict

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError


ALIAS_JOURNAL_TYPES = frozenset({'sale', 'purchase', 'bank', 'credit', 'cash'})


class AccountJournal(models.Model):
    _inherit = 'account.journal'

    def _qing_bank_import_currency(self, bank_account=None):
        self.ensure_one()
        self.check_access('write')
        if self.company_id != self.env.company or self.type != 'bank' or not self.active:
            raise UserError(self.env._("Select an active bank journal in the current company."))
        if not (self.bank_account_id and self.default_account_id and self.suspense_account_id):
            raise UserError(self.env._("Set a bank account, bank ledger account, and suspense account on the journal."))
        if bank_account is not None and bank_account.strip().replace(' ', '') != self.bank_account_id.account_number.replace(' ', ''):
            raise UserError(self.env._("The confirmed account number does not match the journal."))
        return self.currency_id or self.company_id.currency_id

    def _qing_lock_bank_import(self):
        self.ensure_one()
        # A row write also makes concurrent repeatable-read transactions retry.
        self.env.cr.execute("UPDATE account_journal SET write_date = write_date WHERE id = %s", [self.id])

    def _qing_clearing_issues(self, payment_type=None):
        """Read-only diagnosis for the dedicated bank clearing workflow."""
        self.ensure_one()
        self.check_access('read')
        issues = []
        if self.type != 'bank':
            return [self.env._('Select a bank journal.')]
        for account, label in [(self.default_account_id, self.env._('Bank ledger')), (self.suspense_account_id, self.env._('Bank suspense'))]:
            if not account:
                issues.append(self.env._('Configure the account for %s.', label))
            elif not account.active or self.company_id not in account.company_ids:
                issues.append(self.env._('The account for %s is inactive or belongs to another company.', label))
        if self.default_account_id and self.default_account_id == self.suspense_account_id:
            issues.append(self.env._('The suspense and bank ledger accounts must be different.'))
        for kind, methods, label in [('inbound', self.inbound_payment_method_line_ids, self.env._('Incoming')),
                                     ('outbound', self.outbound_payment_method_line_ids, self.env._('Outgoing'))]:
            if payment_type and kind != payment_type:
                continue
            if not methods:
                issues.append(self.env._('Configure a %s payment method.', label))
            for method in methods:
                account = method.payment_account_id
                prefix = self.env._('%s payment method "%s"', label, method.name)
                if not account:
                    issues.append(self.env._('Set a clearing account for %s and check the accounts used on existing payments.', prefix))
                elif account in (self.default_account_id | self.suspense_account_id):
                    issues.append(self.env._('Use a dedicated clearing account for %s.', prefix))
                elif (not account.active or self.company_id not in account.company_ids
                      or account.account_type not in ('asset_current', 'liability_current')
                      or not account.reconcile):
                    issues.append(self.env._('Use an active, reconcilable current asset or liability account in this company for %s.', prefix))
                elif account.currency_id and account.currency_id != (self.currency_id or self.company_id.currency_id):
                    issues.append(self.env._('The currency on the clearing account for %s must match the journal.', prefix))
        return issues

    qing_auto_bank_rules = fields.Boolean(
        string='Apply Automated Bank Rules',
        groups='account.group_account_manager',
        help='Automatically reconcile unambiguous transactions using the automated rules for this bank journal.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        """Allocate native codes before aliases for non-ASCII journal names."""
        if 'import_file' in self.env.context:
            return super().create(vals_list)

        prepared = [dict(values) for values in vals_list]
        reserved_codes = defaultdict(list)
        for values in prepared:
            if values.get('code'):
                company_id = values.get('company_id') or self.env.company.id
                reserved_codes[company_id].append(values['code'])

        Alias = self.env['mail.alias']
        Company = self.env['res.company']
        for values in prepared:
            journal_type = values.get('type')
            if journal_type not in ALIAS_JOURNAL_TYPES or values.get('code') or 'alias_name' in values:
                continue
            name = values.get('name') or values.get('bank_account_number') or values.get('name_placeholder')
            if isinstance(name, dict):
                name = name.get(self.env.lang or 'en_US') or name.get('en_US')
            if not name or (Alias._is_encodable(name) and Alias._sanitize_alias_name(name)):
                continue
            company = Company.browse(values.get('company_id') or self.env.company.id)
            code = self._get_next_journal_default_code(
                journal_type, company, cache=reserved_codes[company.id])
            if code:
                values['code'] = code
                reserved_codes[company.id].append(code)
        return super().create(prepared)

    def action_qing_check_clearing(self):
        self.ensure_one()
        if not self.env.user.has_group('account.group_account_manager') or self.company_id != self.env.company:
            raise AccessError(self.env._('Only accounting managers in the current company can check this configuration.'))
        issues = self._qing_clearing_issues()
        message = '\n'.join(issues) if issues else self.env._('The clearing and suspense configuration passed. Check the journal entries on existing payments individually.')
        return self._qing_notify(message, title=self.env._('Bank Clearing Configuration Check'),
                                 notification_type='warning' if issues else 'success', sticky=True)
