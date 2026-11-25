from odoo import http
from odoo.http import request
import logging
import requests

_logger = logging.getLogger(__name__)

NIA_SELFIE_BASE_URL = 'https://selfie.imsgh.org:2035/skyface'

NIA_CODE_MESSAGES = {
    '00': 'Successful Verification',
    '01': 'Unsuccessful Verification',
    '02': 'Invalid Data',
    '03': 'On NIA watch list (Person needs to go to NIA office to resolve issue with their registration)',
    '04': 'Internal Server Error',
}


class NiaSelfieVerificationController(http.Controller):

    def _get_credentials(self):
        nia_credentials = request.env['res.config.settings'].sudo().get_nia_credentials()
        return {
            'base_url': nia_credentials.get('base_url') or NIA_SELFIE_BASE_URL,
            'merchant_key': nia_credentials.get('merchant_key'),
        }

    def _verify_face(self, verification_type, pin_number, image, data_type='PNG', user_id=None):
        credentials = self._get_credentials()
        merchant_key = credentials.get('merchant_key')
        if not merchant_key:
            return {'success': False, 'error': 'NIA merchant key is not configured. Please configure it in the settings.'}

        payload = {
            'pinNumber': pin_number,
            'image': image,
            'dataType': data_type,
            'center': 'BRANCHLESS',
            'userID': user_id or '',
            'merchantKey': merchant_key,
        }

        endpoint = 'base_64/verification/kyc/face' if verification_type == 'kyc' else 'yes_no/face'
        url = f"{credentials['base_url'].rstrip('/')}/api/v1/third-party/verification/{endpoint}"

        _logger.info("NIA Selfie Verification request to %s for pin %s", url, pin_number)

        try:
            response = requests.post(url, json=payload, timeout=60)
            _logger.info("NIA Selfie Verification response: %s - %s", response.status_code, response.text)

            if response.status_code != 200:
                return {'success': False, 'error': f'NIA API returned status {response.status_code}: {response.text}'}

            result = response.json()
            data = result.get('data') or {}
            code = str(result.get('code') or data.get('code') or '')

            return {
                'success': True,
                'verified': data.get('verified'),
                'code': code,
                'code_message': NIA_CODE_MESSAGES.get(code, 'Unknown response code'),
                'transaction_guid': data.get('transactionGuid'),
                'person': data.get('person'),
                'api_response': result,
            }
        except requests.exceptions.RequestException as e:
            _logger.error("NIA Selfie Verification request error: %s", str(e))
            return {'success': False, 'error': f'Failed to reach NIA Selfie Verification API: {e}'}
        except ValueError as e:
            _logger.error("NIA Selfie Verification invalid JSON response: %s", str(e))
            return {'success': False, 'error': 'NIA API returned an invalid response.'}

    @http.route('/nia/selfie/verify/kyc', type='json', auth='user', methods=['POST'], csrf=False)
    def verify_kyc_face(self, pin_number, image, data_type='PNG', user_id=None, **kwargs):
        """Full KYC face verification against the Ghana Card PIN."""
        if not pin_number or not image:
            return {'success': False, 'error': 'pin_number and image are required.'}
        return self._verify_face('kyc', pin_number, image, data_type=data_type, user_id=user_id)

    @http.route('/nia/selfie/verify/yes_no', type='json', auth='user', methods=['POST'], csrf=False)
    def verify_yes_no_face(self, pin_number, image, data_type='PNG', user_id=None, **kwargs):
        """Yes/No face verification against the Ghana Card PIN."""
        if not pin_number or not image:
            return {'success': False, 'error': 'pin_number and image are required.'}
        return self._verify_face('yes_no', pin_number, image, data_type=data_type, user_id=user_id)
