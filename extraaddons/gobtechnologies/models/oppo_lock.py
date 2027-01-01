from odoo import models, fields, api, _
from odoo.exceptions import UserError
import requests
import json
import logging
import time
import datetime
import math
import re

_logger = logging.getLogger(__name__)

OPPO_API_URL = "https://ilockcardf-isp.apps.coloros.com"

class OppoLock(models.Model):
    _name = 'oppo.lock'
    _description = 'Oppo Device Lock'

    lock_title = fields.Char('Lock Title', required=False)
    lock_message = fields.Text('Lock Message', required=False)
    device_name = fields.Char('Device Name/IMEI', required=False)
    customer_name= fields.Char(string="Customer")
    repayment_id = fields.Many2one('repayment', string='Customer', required=True, ondelete='cascade')
    repayment_state = fields.Selection(related='repayment_id.state', string='Repayment State', store=True)
    phone_no = fields.Char(related='repayment_id.phone_no', string='Phone Number', store=True)
    imei_list = fields.Text('IMEI List', help='JSON array of IMEIs',required=True)
    device_uid = fields.Char('Device UID', required=False, help='Primary IMEI')
    expired_time = fields.Char('Expired Time (ms)', help='Expiration time in milliseconds')
    display_type = fields.Selection([
        ('0', 'Dialog'),
        ('1', 'Full Screen'),
    ], default='1', string='Display Type')

    # Message content fields
    one_day_title = fields.Char('One Day Title', default='Payment Required')
    one_day_content = fields.Text('One Day Content', default='Your plan expires soon. Please pay to continue.')
    three_day_title = fields.Char('Three Day Title', default='Payment Overdue')
    three_day_content = fields.Text('Three Day Content', default='Your device will lock if payment is not made.')
    seven_day_title = fields.Char('Seven Day Title', default='Device Locked')
    seven_day_content = fields.Text('Seven Day Content', default='Your device is locked. Please pay to unlock.')

    status = fields.Selection([
        ('-1', 'Error'),
        ('0', 'Normal'),
        ('1', 'Locked'),
        ('2', 'Locking'),
        ('3', 'Completed'),
        ('4', 'Completing'),
        ('5', 'Unlocking'),
        ('7', 'Activating'),
        ('8', 'Releasing PhoneLOCK'),
        ('9', 'Released PhoneLOCK'),
        ('10', 'Releasing SIMLOCK'),
        ('11', 'Released SIMLOCK'),
        ('12', 'Deleting'),
        ('13', 'Deleted'),
        ('14', 'CK Unlock'),
    ], default='0', string='Lock Status')
    lock_date = fields.Datetime('Lock Date')
    api_response = fields.Text('API Response', readonly=True)
    x_sign = fields.Char('Generated X-Sign', readonly=True)
    
    # Prepaid edit tracking fields
    last_prepaid_edit_date = fields.Datetime('Last Prepaid Edit Date', readonly=True)
    last_prepaid_edit_days = fields.Integer('Last Prepaid Edit Days', readonly=True)
    prepaid_edit_count = fields.Integer('Prepaid Edit Count', readonly=True, default=0)
    
    # @api.onchange('device_uid')
    # def _onchange_device_uid(self):
    #     """Auto-populate imei_list with device_uid"""
    #     if self.device_uid:
    #         self.imei_list = json.dumps([self.device_uid])
    #         self.name = self.device_uid

    @api.onchange('repayment_id')
    def _onchange_repayment_id(self):
        """Auto-populate imei_list from repayment product lines"""
        if self.repayment_id and self.repayment_id.product_lines:
            imeis = []
            for line in self.repayment_id.product_lines:
                if line.lot_id:
                    for lot in line.lot_id:
                        if lot.name:
                            imeis.append(lot.name)

            if imeis:
                self.imei_list = json.dumps(imeis)
                # Set device_uid to the first IMEI if not set
                # if not self.device_uid and imeis:
                #     self.device_uid = imeis[0]
                #     self.name = imeis[0]

    def _generate_x_sign(self, request_body):
        """Generate x-sign signature using the signing server"""
        self.ensure_one()

        oppo_credentials = self.env['res.config.settings'].get_oppo_credentials()
        carrier_code = oppo_credentials.get('carrier_code')
        token = oppo_credentials.get('token')
        signature_server_url = oppo_credentials.get('signature_server_url')

        _logger.info(f"=== X-Sign Generation ===")
        _logger.info(f"Carrier Code: {carrier_code}")
        _logger.info(f"Token: {token}")
        _logger.info(f"Signature Server URL: {signature_server_url}")

        if not carrier_code or not token:
            raise UserError(_('Oppo carrier code or token is not configured. Please configure it in the settings.'))

        if not signature_server_url:
            raise UserError(_('Signature server URL is not configured. Please configure it in the settings.'))

        # Stringify the request body as JSON (matching PHP encoding)
        data_string = json.dumps(request_body, ensure_ascii=False, separators=(',', ':'))

        _logger.info(f"Data String for signature: {data_string}")

        payload = {
            "carrierCode": carrier_code,
            "token": token,
            "data": data_string
        }

        try:
            response = requests.post(
                signature_server_url,
                headers={'Content-Type': 'application/json'},
                json=payload
            )
            response.raise_for_status()

            response_data = response.json()
            _logger.info(f"Signature server response: {response_data}")

            if response_data.get('status') == 'success':
                return response_data.get('x-sign')
            else:
                raise UserError(_('Failed to generate x-sign: %s') % response_data.get('error', 'Unknown error'))

        except requests.exceptions.RequestException as e:
            _logger.error(f"Error calling signature server: {e}")
            raise UserError(_('Failed to connect to signature server: %s') % str(e))

    

    def action_get_device_status(self):
        """Get device status from Oppo API"""
        for record in self:
            oppo_credentials = self.env['res.config.settings'].get_oppo_credentials()
            carrier_code = oppo_credentials.get('carrier_code')

            if not carrier_code:
                raise UserError(_('Oppo carrier code is not configured. Please configure it in the settings.'))

            # Use device_uid if available, otherwise use imei_list
            if record.device_uid:
                request_body = {
                    "deviceUid": record.device_uid
                }
            else:
                try:
                    imei_list = json.loads(record.imei_list) if isinstance(record.imei_list, str) else []
                except json.JSONDecodeError:
                    imei_list = []

                if not imei_list:
                    raise UserError(_('Device UID or IMEI list is required to check status.'))

                request_body = {
                    "imeiList": imei_list
                }

            # Generate x-sign
            x_sign = record._generate_x_sign(request_body)
            record.x_sign = x_sign

            # Generate transaction ID
            # import uuid
            # transaction_id = str(uuid.uuid4())

            # Call Oppo API
            headers = {
                'Content-Type': 'application/json',
                'x-carrier-code': carrier_code,
                'x-sign': x_sign,
                # 'x-transactionId': transaction_id
            }

            try:
                response = requests.post(
                    f"{OPPO_API_URL}/getStatus",
                    headers=headers,
                    json=request_body
                )
                response.raise_for_status()

                response_data = response.json()
                _logger.info(f"Oppo getStatus API response: {response_data}")

                record.api_response = json.dumps(response_data, indent=2)

                # Map API status codes to our status field
                api_status = response_data.get('status')

                new_status = str(api_status) if api_status is not None else '-1'
                record.write({'status': new_status})

                return {
                    'status': new_status,
                    'api_status': api_status,
                    'info': response_data.get('info', ''),
                    'result': response_data.get('result', '')
                }

            except requests.exceptions.RequestException as e:
                _logger.error(f"Error calling Oppo getStatus API: {e}")
                record.write({'status': '-1'})
                raise UserError(_('Failed to get device status from Oppo API: %s') % str(e))


    def action_complete_device(self):
        """Complete device lock using Oppo complete API"""
        for record in self:
            # Check if the linked repayment record is fully paid
            if not record.repayment_id or record.repayment_id.state != 'paid':
                raise UserError(_('This device cannot be completed because the linked repayment record is not fully paid. Please ensure the customer has completed all payments before completing the device.'))

            oppo_credentials = self.env['res.config.settings'].get_oppo_credentials()
            carrier_code = oppo_credentials.get('carrier_code')

            if not carrier_code:
                raise UserError(_('Oppo carrier code is not configured. Please configure it in the settings.'))

            # Build request body (deviceUid only, matching the complete API)
            if not record.device_uid:
                raise UserError(_('Device UID is required to complete the device.'))

            request_body = {
                "deviceUid": record.device_uid
            }

            # Generate x-sign
            x_sign = record._generate_x_sign(request_body)
            record.x_sign = x_sign

            # Call Oppo API
            headers = {
                'Content-Type': 'application/json',
                'x-carrier-code': carrier_code,
                'x-sign': x_sign,
            }

            try:
                response = requests.post(
                    f"{OPPO_API_URL}/complete",
                    headers=headers,
                    json=request_body
                )
                response.raise_for_status()

                response_data = response.json()
                _logger.info(f"Oppo complete API response: {response_data}")

                record.api_response = json.dumps(response_data, indent=2)

                if response_data.get('code') == 0:
                    record.write({'status': '3'})  # Completed
                    return {
                        'success': True,
                        'result': response_data.get('result', ''),
                        'info': response_data.get('info', ''),
                    }
                else:
                    record.write({'status': '-1'})
                    return {
                        'success': False,
                        'error': response_data.get('errorInfo', response_data.get('message', 'Unknown error')),
                    }

            except requests.exceptions.RequestException as e:
                _logger.error(f"Error calling Oppo complete API: {e}")
                record.write({'status': '-1'})
                raise UserError(_('Failed to complete device from Oppo API: %s') % str(e))


    def _calculate_days_from_payment(self, payment_amount, expected_to_pay, repayment_frequency):
        """Calculate number of days from payment amount based on repayment frequency"""
        if expected_to_pay == 0:
            return 0
        
        base_days = payment_amount / expected_to_pay
        frequency_days = int(repayment_frequency)
        
        return int(base_days * frequency_days)



    def action_edit_prepaid(self, payment_amount, repayment_frequency, _retry_deadline=None, _allow_expiry_retry=True):
        _logger.info("Action Edit Prepaid called")
        """Edit device lock using Oppo prepaid/edit API"""
        for record in self:
            if not record.repayment_id:
                raise UserError(_('Repayment ID is required for prepaid edit.'))
            
            # Lock device immediately if payment_amount is 0 (grace period lock)
            if payment_amount == 0:
                days = 0
            else:
                expected_to_pay = record.repayment_id.expected_to_pay
                if not expected_to_pay:
                    raise UserError(_('Expected to pay amount is not set on the repayment record.'))
                    
                # Check if this is the first payment (only one payment line exists)
                is_first_payment = len(record.repayment_id.payment_lines) == 1

                # If first payment is deposit, always unlock for 1 day
                if is_first_payment:
                    days = 1
                else:
                    # Calculate days from payment for subsequent payments
                    days = record._calculate_days_from_payment(payment_amount, expected_to_pay, repayment_frequency)

                    # Skip API call if payment is less than expected
                    if payment_amount < expected_to_pay:
                        _logger.info(f"Prepaid edit skipped: payment {payment_amount} is less than expected {expected_to_pay}")
                        record.repayment_id.message_post(
                            body=f'Payment GHS {payment_amount} is less than expected GHS {expected_to_pay}. Pay the full amount to unlock the device.',
                            message_type='comment',
                            subtype_xmlid='mail.mt_note'
                        )
                        return {'success': False, 'deadline': None}


            
            # Get oppo credentials
            oppo_credentials = self.env['res.config.settings'].get_oppo_credentials()
            carrier_code = oppo_credentials.get('carrier_code')
            
            if not carrier_code:
                raise UserError(_('Oppo carrier code is not configured. Please configure it in the settings.'))
            
            # Parse IMEI list (required even when using deviceUid)
            try:
                imei_list = json.loads(record.imei_list) if isinstance(record.imei_list, str) else []
            except json.JSONDecodeError:
                imei_list = []

            # Calculate deadline: if the device is still unlocked (existing lock_deadline is in the
            # future), ADD the new days on top of the remaining window instead of resetting from now.
            now = fields.Datetime.now()
            remaining = record.repayment_id.lock_deadline

            if _retry_deadline:
                deadline = _retry_deadline
                _logger.info(f"Using Oppo retry deadline: {deadline}")
            elif payment_amount != 0 and remaining and remaining > now:
                # Phone still unlocked -> extend the existing deadline by the new days
                # (preserves leftover days, hours, minutes and seconds from the previous payment)
                deadline = remaining + datetime.timedelta(days=days)
                _logger.info(f"Extending existing deadline {remaining} by {days} day(s) -> {deadline}")
            else:
                # First payment, phone already locked/expired, or lock command (payment_amount == 0)
                # -> always start counting from now
                deadline = now + datetime.timedelta(days=days)
                # For grace period locks (days == 0), ensure deadline is at least 1 hour in the future
                # to satisfy Oppo's requirement that expiredTime must be greater than current timestamp
                if days == 0:
                    deadline = now + datetime.timedelta(hours=1)
                    _logger.info(f"Grace period lock: using minimum 1-hour deadline {deadline}")

            # Ensure deadline is at least 60 seconds ahead of the previous expired_time
            # to avoid "Cannot reuse the last configured or effective expiration time" errors.
            if not _retry_deadline and record.expired_time and deadline > now:
                try:
                    prev_expired_ms = int(record.expired_time)
                    prev_expired_dt = datetime.datetime.fromtimestamp(prev_expired_ms / 1000)
                    min_deadline = prev_expired_dt + datetime.timedelta(seconds=60)
                    if deadline <= min_deadline:
                        deadline = min_deadline
                        _logger.info(f"Deadline nudged ahead to be 60s after previous expiry: {deadline}")
                except (ValueError, OSError):
                    pass

            _logger.info(f'Expire time => {str(int(deadline.timestamp() * 1000))}')

            if not imei_list:
                raise UserError(_('IMEI list is required for prepaid edit.'))
            
            # Build request body (always include imeiList and deviceUid)
            request_body = {
                "imeiList": imei_list,
                "deviceUid": record.device_uid or (imei_list[0] if imei_list else ""),
                "expiredTime": str(int(deadline.timestamp() * 1000)),
                "displayType": int(record.display_type),
                "oneDayTitle": str(record.one_day_title) or "Payment Required",
                "oneDayContent": str(record.one_day_content) or "Your plan expires soon. Please pay to continue.",
                "threeDayTitle": str(record.three_day_title) or "Payment Overdue",
                "threeDayContent": str(record.three_day_content) or "Your device will lock if payment is not made.",
                "sevenDayTitle": str(record.seven_day_title) or "Device Locked",
                "sevenDayContent": str(record.seven_day_content) or "Your device is locked. Please pay to unlock.",
            }

            # Generate X-Sign
            try:
                x_sign = record._generate_x_sign(request_body)
                record.x_sign = x_sign
                
                _logger.info(f"Prepaid edit - X-Sign: {x_sign}")
                _logger.info(f"Prepaid edit - Carrier Code: {carrier_code}")
                _logger.info(f"Prepaid edit - Days: {days}, Payment Amount: {payment_amount}")
                
                # Call Oppo API
                headers = {
                    'Content-Type': 'application/json',
                    'x-carrier-code': carrier_code,
                    'x-sign': x_sign
                }

                # Serialize compactly so sent body exactly matches what was signed
                body_string = json.dumps(request_body, ensure_ascii=False, separators=(',', ':'))

                _logger.info(f"Body string: {body_string}")
                
                response = requests.post(
                    f"{OPPO_API_URL}/prepaid/edit",
                    headers=headers,
                    data=body_string
                )
                response.raise_for_status()
                
                response_data = response.json()
                _logger.info(f"Oppo prepaid/edit API response: {response_data}")
                
                record.api_response = json.dumps(response_data, indent=2)
                
                if response_data.get('code') == 0:
                    record.write({
                        'last_prepaid_edit_date': fields.Datetime.now(),
                        'last_prepaid_edit_days': days,
                        'prepaid_edit_count': record.prepaid_edit_count + 1,
                        # Store the actual device expiry (ms) as sent to Oppo, as source of truth
                        'expired_time': str(int(deadline.timestamp() * 1000)),
                    })
                    # Refresh device status from Oppo
                    record.action_get_device_status()


                    # Calculate total remaining days for the message
                    total_days = days
                    if remaining and remaining > now:
                        remaining_days = (remaining - now).days
                        total_days = remaining_days + days
                        message = f'Prepaid edit successful: Previous remaining {remaining_days} day(s) + {days} day(s) added. Total days to be unlocked is {total_days} day(s). Payment amount: GHS {payment_amount}'
                    else:
                        message = f'Prepaid edit successful: Device will remain unlocked for {days} day(s). Payment amount: GHS {payment_amount}'

                        
                    record.repayment_id.message_post(
                        body=message,
                        message_type='comment',
                        subtype_xmlid='mail.mt_note'
                    )
                    _logger.info(f"Prepaid edit successful for repayment {record.repayment_id.unique_id}")
                    return {'success': True, 'deadline': deadline}
                else:
                    # If Oppo rejected due to expiry collision, parse the timestamp and retry once
                    error = response_data.get('error') or {}
                    error_data = (
                        response_data.get('data')
                        or response_data.get('message')
                        or error.get('message')
                        or ''
                    )
                    expiry_match = re.search(r'expiration time:\s*(\d+)', str(error_data))
                    if expiry_match and _allow_expiry_retry:
                        oppo_expiry_sec = int(expiry_match.group(1))
                        record.write({'expired_time': str(oppo_expiry_sec * 1000)})
                        new_deadline = datetime.datetime.fromtimestamp(oppo_expiry_sec) + datetime.timedelta(seconds=60)
                        _logger.info(f"Oppo rejected expiry — retrying with deadline {new_deadline}")
                        return record.action_edit_prepaid(
                            payment_amount,
                            repayment_frequency,
                            _retry_deadline=new_deadline,
                            _allow_expiry_retry=False,
                        )

                    record.write({'status': '-1'})
                    record.repayment_id.message_post(
                        body=f'Prepaid edit failed: {response_data.get("errorInfo", response_data.get("message", "Unknown error"))} | Full response: {response_data}',
                        message_type='comment',
                        subtype_xmlid='mail.mt_note'
                    )
                    return {'success': False, 'deadline': None}
                    
            except requests.exceptions.RequestException as e:
                _logger.error(f"Error calling Oppo prepaid/edit API: {e}")
                record.write({'status': '-1'})
                raise UserError(_('Failed to complete prepaid edit from Oppo API: %s') % str(e))

    def action_decrease_days(self, hours=0, minutes=0, seconds=0):
        """Decrease the expired time by the specified hours, minutes, and seconds using Oppo API"""
        # Convert to integers in case they're passed as strings
        hours = int(hours or 0)
        minutes = int(minutes or 0)
        seconds = int(seconds or 0)

        total_seconds = hours * 3600 + minutes * 60 + seconds
        if total_seconds <= 0:
            raise UserError(_('Please specify at least one value greater than zero.'))

        for record in self:
            if not record.expired_time:
                raise UserError(_('Device has no expiry time set.'))
            
            try:
                current_expired_ms = int(record.expired_time)
            except (ValueError, TypeError):
                raise UserError(_('Invalid expiry time format.'))
            
            # Calculate new expiry time
            current_expired_dt = datetime.datetime.fromtimestamp(current_expired_ms / 1000)
            new_expired_dt = current_expired_dt - datetime.timedelta(hours=hours, minutes=minutes, seconds=seconds)

            # Validate: new expiry must be in the future (Oppo API requirement)
            now = datetime.datetime.now()
            if new_expired_dt <= now:
                remaining = current_expired_dt - now
                remaining_hours = remaining.total_seconds() / 3600
                max_hours = remaining_hours - 0.01  # small buffer
                if max_hours <= 0:
                    raise UserError(_('Device expiry is already in the past. Cannot decrease further.'))
                max_h = int(max_hours)
                max_m = int((max_hours - max_h) * 60)
                raise UserError(_(
                    'Cannot decrease by %s: only %s remaining (until %s). '
                    'The expiry would fall in the past. '
                    'Maximum decrease allowed: %d hour(s) %d minute(s).'
                ) % (
                    self._format_duration(hours, minutes, seconds),
                    self._format_duration(0, remaining_hours),
                    current_expired_dt.strftime('%Y-%m-%d %H:%M:%S'),
                    max_h, max_m,
                ))
            # Ensure new expiry is at least 1 hour in the future to satisfy Oppo's requirement
            if new_expired_dt <= now + datetime.timedelta(hours=1):
                new_expired_dt = now + datetime.timedelta(hours=1)
                _logger.info(f"Decrease days: nudged expiry to minimum 1-hour deadline {new_expired_dt}")

            new_expired_ms = str(int(new_expired_dt.timestamp() * 1000))
            
            # Get oppo credentials
            oppo_credentials = self.env['res.config.settings'].get_oppo_credentials()
            carrier_code = oppo_credentials.get('carrier_code')
            
            if not carrier_code:
                raise UserError(_('Oppo carrier code is not configured. Please configure it in the settings.'))
            
            # Parse IMEI list
            try:
                imei_list = json.loads(record.imei_list) if isinstance(record.imei_list, str) else []
            except json.JSONDecodeError:
                imei_list = []
            
            if not imei_list:
                raise UserError(_('IMEI list is required for prepaid edit.'))
            
            # Build request body (same structure as action_edit_prepaid)
            request_body = {
                "imeiList": imei_list,
                "deviceUid": record.device_uid or (imei_list[0] if imei_list else ""),
                "expiredTime": new_expired_ms,
                "displayType": int(record.display_type),
                "oneDayTitle": str(record.one_day_title) or "Payment Required",
                "oneDayContent": str(record.one_day_content) or "Your plan expires soon. Please pay to continue.",
                "threeDayTitle": str(record.three_day_title) or "Payment Overdue",
                "threeDayContent": str(record.three_day_content) or "Your device will lock if payment is not made.",
                "sevenDayTitle": str(record.seven_day_title) or "Device Locked",
                "sevenDayContent": str(record.seven_day_content) or "Your device is locked. Please pay to unlock.",
            }
            
            # Generate X-Sign
            try:
                x_sign = record._generate_x_sign(request_body)
                record.x_sign = x_sign
                
                _logger.info(f"Decrease days - X-Sign: {x_sign}")
                _logger.info(f"Decrease days - Carrier Code: {carrier_code}")
                _logger.info(f"Decrease days - Decrease: {hours}h {minutes}m {seconds}s")
                _logger.info(f"Decrease days - New expiry time: {new_expired_ms}")
                
                # Call Oppo API
                headers = {
                    'Content-Type': 'application/json',
                    'x-carrier-code': carrier_code,
                    'x-sign': x_sign
                }
                
                # Serialize compactly so sent body exactly matches what was signed
                body_string = json.dumps(request_body, ensure_ascii=False, separators=(',', ':'))
                
                _logger.info(f"Body string: {body_string}")
                
                response = requests.post(
                    f"{OPPO_API_URL}/prepaid/edit",
                    headers=headers,
                    data=body_string
                )
                response.raise_for_status()
                
                response_data = response.json()
                _logger.info(f"Oppo prepaid/edit API response (decrease days): {response_data}")
                
                record.api_response = json.dumps(response_data, indent=2)
                
                if response_data.get('code') == 0:
                    record.write({
                        'last_prepaid_edit_date': fields.Datetime.now(),
                        'last_prepaid_edit_days': -total_seconds,  # Negative to indicate decrease
                        'prepaid_edit_count': record.prepaid_edit_count + 1,
                        'expired_time': new_expired_ms,
                    })
                    # Also update the repayment's lock_deadline to keep customer dashboard in sync
                    if record.repayment_id:
                        record.repayment_id.write({
                            'lock_deadline': new_expired_dt
                        })
                    # Refresh device status from Oppo
                    record.action_get_device_status()
                    
                    decrease_label = self._format_duration(hours, minutes, seconds)
                    message = f'Decreased expiry time by {decrease_label}. New expiry: {new_expired_dt.strftime("%Y-%m-%d %H:%M:%S")}'
                    record.repayment_id.message_post(
                        body=message,
                        message_type='comment',
                        subtype_xmlid='mail.mt_note'
                    )
                    _logger.info(f"Decrease days successful for device {record.id}")
                    
                    return {
                        'success': True,
                        'new_expired_time': new_expired_ms,
                        'days_decreased': total_seconds,
                    }
                else:
                    record.write({'status': '-1'})
                    record.repayment_id.message_post(
                        body=f'Decrease days failed: {response_data.get("errorInfo", response_data.get("message", "Unknown error"))} | Full response: {response_data}',
                        message_type='comment',
                        subtype_xmlid='mail.mt_note'
                    )
                    return {
                        'success': False,
                        'error': response_data.get('errorInfo', response_data.get('message', 'Unknown error'))
                    }
                    
            except requests.exceptions.RequestException as e:
                _logger.error(f"Error calling Oppo prepaid/edit API (decrease days): {e}")
                record.write({'status': '-1'})
                raise UserError(_('Failed to decrease expiry time from Oppo API: %s') % str(e))

    @staticmethod
    def _format_duration(hours=0, minutes=0, seconds=0):
        """Return a human-readable string like '2 hours, 30 minutes, 15 seconds'"""
        parts = []
        if hours > 0:
            parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
        if minutes > 0:
            parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
        if seconds > 0:
            parts.append(f"{seconds} second{'s' if seconds != 1 else ''}")
        return ', '.join(parts) if parts else '0'

