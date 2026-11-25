from odoo import fields, models


class NiaVerificationWizard(models.TransientModel):
    _name = 'nia.verification.wizard'
    _description = 'NIA Verification Response Viewer'

    repayment_id = fields.Many2one('repayment', string='Customer', readonly=True)
    nia_verification_response = fields.Text(
        string='NIA Response (JSON)', readonly=True)
