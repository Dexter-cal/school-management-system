"""Bitende SMS viewsets: comms (split from the former monolithic views.py)."""
from .common import *  # noqa: F401,F403  (helpers, constants, permission classes)
from .common import (  # explicit imports for names used below
    ADMIN_ROLE_LIST,
    IsFinanceUser,
    IsSuperUser,
    _attempt_delivery,
    _build_credential_health_summary,
    _compose_document_body,
    _refresh_campaign_summary,
    _require_term_window,
    _role_matches_library_scope,
    _run_campaign,
    _storage_name_for_upload,
    _truthy,
    _validate_document_upload_bytes,
    _validate_image_upload_bytes,
    _validate_upload_filename,
    get_client_ip,
    get_role,
    get_system_setting,
    is_admin_role,
    logger,
    notify_roles,
    notify_user,
)

__all__ = ['AIToolsViewSet', 'APICredentialViewSet', 'AnnouncementViewSet', 'ChatMessageViewSet', 'CommunicationCampaignViewSet', 'CommunicationDeliveryViewSet', 'EventViewSet', 'NotificationViewSet', 'SecurityAdminViewSet', 'SecurityAuditLogViewSet', 'SystemSettingViewSet', 'UploadViewSet']


class SecurityAuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = SecurityAuditLog.objects.all().order_by('-timestamp')
    serializer_class = SecurityAuditLogSerializer
    permission_classes = [IsSuperUser]

    def get_queryset(self):
        qs = super().get_queryset()
        event_type = (self.request.query_params.get('event_type') or '').strip()
        q = (self.request.query_params.get('q') or '').strip()
        user_id = (self.request.query_params.get('user_id') or '').strip()
        since_days = (self.request.query_params.get('since_days') or '').strip()
        if event_type:
            qs = qs.filter(event_type__icontains=event_type)
        if user_id.isdigit():
            qs = qs.filter(user_id=int(user_id))
        if since_days.isdigit():
            try:
                days = int(since_days)
                if days > 0:
                    qs = qs.filter(timestamp__gte=(timezone.now() - timedelta(days=days)))
            except Exception:
                pass
        if q:
            qs = qs.filter(
                Q(event_type__icontains=q)
                | Q(details__icontains=q)
                | Q(user__username__icontains=q)
            )

        # Optional limit/offset for the SPA (offset enables "Load more").
        lim = (self.request.query_params.get('limit') or '').strip()
        off = (self.request.query_params.get('offset') or '').strip()
        if lim.isdigit():
            try:
                n = int(lim)
                if 1 <= n <= 500:
                    if off.isdigit() and int(off) > 0:
                        qs = qs[int(off):int(off) + n]
                    else:
                        qs = qs[:n]
            except Exception:
                pass
        return qs


class APICredentialViewSet(viewsets.ModelViewSet):
    queryset = APICredential.objects.all().order_by('-updated_at')
    serializer_class = APICredentialSerializer
    permission_classes = [IsSuperUser]

    def get_permissions(self):
        if getattr(self, 'action', None) in ['health', 'history']:
            return [IsFinanceUser()]
        return [permission() for permission in self.permission_classes]

    @action(detail=False, methods=['get'], url_path='health')
    def health(self, request):
        return Response(_build_credential_health_summary())

    @action(detail=False, methods=['get'], url_path='history')
    def history(self, request):
        svc = (request.query_params.get('service_name') or '').strip()
        credential_q = (request.query_params.get('credential') or '').strip()
        failures_only = _truthy(request.query_params.get('failures_only'))
        limit_q = (request.query_params.get('limit') or '').strip()
        limit = int(limit_q) if limit_q.isdigit() else 50
        limit = max(1, min(limit, 200))

        qs = APICredentialHealthLog.objects.select_related('credential', 'verified_by').all()
        if svc:
            qs = qs.filter(service_name=svc)
        if credential_q.isdigit():
            qs = qs.filter(credential_id=int(credential_q))
        if failures_only:
            qs = qs.filter(is_ok=False)
        return Response(APICredentialHealthLogSerializer(qs[:limit], many=True).data)

    @action(detail=True, methods=['post'], url_path='verify')
    def verify(self, request, pk=None):
        """
        Best-effort verification of credentials.
        Some providers require outbound network access; when unavailable, we still validate required fields.
        """
        cred = self.get_object()
        svc = cred.service_name

        def _record(is_ok: bool, detail: str, extra: dict | None):
            cred.last_verified_at = timezone.now()
            cred.last_verify_ok = bool(is_ok)
            cred.last_verify_detail = str(detail or '')
            cred.last_verify_extra = extra or {}
            cred.save(update_fields=['last_verified_at', 'last_verify_ok', 'last_verify_detail', 'last_verify_extra', 'updated_at'])
            APICredentialHealthLog.objects.create(
                credential=cred,
                service_name=cred.service_name,
                verified_by=request.user,
                is_ok=bool(is_ok),
                detail=str(detail or ''),
                extra=extra or {},
                verified_at=cred.last_verified_at,
            )

            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='API_CREDENTIAL_VERIFY_OK' if is_ok else 'API_CREDENTIAL_VERIFY_FAIL',
                ip_address=get_client_ip(request),
                details=f"{svc}: {detail}",
            )

        def ok(detail, extra=None):
            _record(True, detail, extra or {})
            return Response({'ok': True, 'service': svc, 'detail': detail, 'extra': extra or {}}, status=status.HTTP_200_OK)

        def bad(detail, extra=None, code=status.HTTP_400_BAD_REQUEST):
            _record(False, detail, extra or {})
            extra_payload = extra or {}
            friendly_detail = detail
            nested_error = None
            if isinstance(extra_payload, dict):
                nested_error = extra_payload.get('error') or extra_payload.get('response')
            if nested_error:
                friendly_detail = f'{detail} {nested_error}'
            return Response({'ok': False, 'service': svc, 'detail': friendly_detail, 'extra': extra_payload}, status=code)

        def parse_json_response(resp):
            try:
                data = resp.json()
            except Exception:
                data = None
            if isinstance(data, dict):
                return data
            return {'text': (getattr(resp, 'text', '') or '')[:500]}

        def extract_access_token(data):
            if not isinstance(data, dict):
                return None
            token = data.get('access_token')
            if token:
                return token
            nested = data.get('data')
            if isinstance(nested, dict):
                return nested.get('access_token') or nested.get('token')
            return data.get('token')

        try:
            return self._perform_verification(request, cred, svc, ok, bad, parse_json_response, extract_access_token)
        except Exception as e:
            logger.exception('API credential verification exception for %s', svc)
            return bad(f'Verification failed due to an error: {e}', {'error': str(e)}, code=status.HTTP_400_BAD_REQUEST)

    def _perform_verification(self, request, cred, svc, ok, bad, parse_json_response, extract_access_token):
        # Field presence checks first.
        if svc == 'google_oauth':
            if not cred.client_id or not cred.client_secret:
                return bad('Missing client_id or client_secret.')
            return ok('Google OAuth fields present. Live verification requires OAuth flow and is not performed here.')

        if svc == 'twilio_sms':
            if not cred.client_id or not cred.client_secret:
                return bad('Missing Account SID (client_id) or Auth Token (client_secret).')
            try:
                from twilio.rest import Client
                client = Client(cred.client_id, cred.client_secret)
                # Minimal live check: fetch account record.
                acc = client.api.accounts(cred.client_id).fetch()
                return ok('Twilio credentials verified.', {'status': getattr(acc, 'status', None), 'friendly_name': getattr(acc, 'friendly_name', None)})
            except Exception as e:
                return bad('Twilio live verification failed (network or invalid credentials).', {'error': str(e)}, code=status.HTTP_422_UNPROCESSABLE_ENTITY)

        if svc == 'mtn_momo':
            x = cred.extra_data or {}
            api_user = (cred.client_id or '').strip()
            api_secret = (cred.client_secret or '').strip()
            subscription_key = (cred.api_key or '').strip()
            environment = (x.get('environment') or 'sandbox').strip().lower()
            product = (x.get('product') or 'collection').strip().lower() or 'collection'
            base_url = (x.get('base_url') or '').strip().rstrip('/')
            token_path = (x.get('token_path') or f'/{product}/token/').strip()

            missing = []
            if not api_user:
                missing.append('api_user')
            if not api_secret:
                missing.append('api_secret')
            if not subscription_key:
                missing.append('subscription_key')
            if missing:
                return bad('Missing MTN MoMo fields.', {'missing': missing})

            if not base_url:
                if environment in ['sandbox', 'test', 'uat']:
                    base_url = 'https://sandbox.momodeveloper.mtn.com'
                else:
                    return bad('Missing MTN base_url for this environment.', {'missing': ['base_url'], 'environment': environment})

            if not token_path.startswith('/'):
                token_path = '/' + token_path

            auth_value = base64.b64encode(f'{api_user}:{api_secret}'.encode('utf-8')).decode('ascii')
            headers = {
                'Authorization': f'Basic {auth_value}',
                'Ocp-Apim-Subscription-Key': subscription_key,
                'Accept': 'application/json',
            }
            if environment:
                headers['X-Target-Environment'] = environment

            try:
                r = requests.post(f'{base_url}{token_path}', headers=headers, timeout=8)
                payload = parse_json_response(r)
                if r.status_code == 200:
                    access_token = extract_access_token(payload)
                    return ok(
                        'MTN MoMo token request succeeded.',
                        {
                            'environment': environment,
                            'product': product,
                            'base_url': base_url,
                            'token_path': token_path,
                            'has_access_token': bool(access_token),
                            'expires_in': payload.get('expires_in'),
                        },
                    )
                return bad(
                    'MTN MoMo token request failed.',
                    {
                        'environment': environment,
                        'product': product,
                        'base_url': base_url,
                        'token_path': token_path,
                        'status_code': r.status_code,
                        'response': payload,
                    },
                    code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                )
            except Exception as e:
                return bad(
                    'MTN MoMo live verification failed (network or invalid credentials).',
                    {
                        'environment': environment,
                        'product': product,
                        'base_url': base_url,
                        'token_path': token_path,
                        'error': str(e),
                    },
                    code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                )

        if svc == 'airtel_money':
            x = cred.extra_data or {}
            client_id = (cred.client_id or '').strip()
            client_secret = (cred.client_secret or '').strip()
            api_key = (cred.api_key or '').strip()
            environment = (x.get('environment') or '').strip().lower()
            base_url = (x.get('base_url') or '').strip().rstrip('/')
            token_url = (x.get('token_url') or '').strip()
            if not token_url and base_url:
                token_url = base_url + '/auth/oauth2/token'

            auth_style = (x.get('auth_style') or 'body').strip().lower()
            payload_format = (x.get('payload_format') or 'json').strip().lower()
            grant_type = (x.get('grant_type') or 'client_credentials').strip() or 'client_credentials'
            country = (x.get('country') or '').strip()
            currency = (x.get('currency') or '').strip()

            missing = []
            if not client_id:
                missing.append('client_id')
            if not client_secret:
                missing.append('client_secret')
            if not token_url:
                missing.append('token_url')
            if missing:
                return bad('Missing Airtel Money fields.', {'missing': missing})

            headers = {'Accept': 'application/json'}
            if country:
                headers['X-Country'] = country
            if currency:
                headers['X-Currency'] = currency

            if auth_style == 'basic':
                auth_value = base64.b64encode(f'{client_id}:{client_secret}'.encode('utf-8')).decode('ascii')
                headers['Authorization'] = f'Basic {auth_value}'
                body = {'grant_type': grant_type}
                if api_key:
                    body['api_key'] = api_key
            else:
                body = {
                    'client_id': client_id,
                    'client_secret': client_secret,
                    'grant_type': grant_type,
                }
                if api_key:
                    body['api_key'] = api_key

            try:
                if payload_format == 'form':
                    r = requests.post(token_url, data=body, headers=headers, timeout=8)
                else:
                    headers['Content-Type'] = 'application/json'
                    r = requests.post(token_url, json=body, headers=headers, timeout=8)
                payload = parse_json_response(r)
                if 200 <= r.status_code < 300:
                    access_token = extract_access_token(payload)
                    return ok(
                        'Airtel Money token request succeeded.',
                        {
                            'environment': environment,
                            'token_url': token_url,
                            'auth_style': auth_style,
                            'payload_format': payload_format,
                            'has_access_token': bool(access_token),
                            'expires_in': payload.get('expires_in'),
                        },
                    )
                return bad(
                    'Airtel Money token request failed.',
                    {
                        'environment': environment,
                        'token_url': token_url,
                        'auth_style': auth_style,
                        'payload_format': payload_format,
                        'status_code': r.status_code,
                        'response': payload,
                    },
                    code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                )
            except Exception as e:
                return bad(
                    'Airtel Money live verification failed (network or invalid credentials).',
                    {
                        'environment': environment,
                        'token_url': token_url,
                        'auth_style': auth_style,
                        'payload_format': payload_format,
                        'error': str(e),
                    },
                    code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                )

        if svc == 'email_smtp':
            # We store host/password in client_id/client_secret; the rest lives in extra_data.
            x = cred.extra_data or {}
            host = (cred.client_id or '').strip()
            password = (cred.client_secret or '').strip()
            port = (x.get('port') or '').strip() if isinstance(x.get('port'), str) else x.get('port')
            username = (x.get('username') or '').strip()
            missing = []
            if not host:
                missing.append('host')
            if not port:
                missing.append('port')
            if not username:
                missing.append('username')
            if not password:
                missing.append('password')
            if missing:
                return bad('Missing SMTP fields (host/password + extra fields).', {'missing': missing})
            use_tls = str(x.get('use_tls') or 'true').strip().lower() not in ('0', 'false', 'no')
            try:
                import smtplib

                with smtplib.SMTP(host, int(port), timeout=10) as server:
                    server.ehlo()
                    if use_tls:
                        server.starttls()
                        server.ehlo()
                    server.login(username, password)
                return ok('SMTP login succeeded.', {'host': host, 'port': int(port), 'username': username, 'use_tls': use_tls})
            except Exception as e:
                return bad('SMTP live verification failed (network or invalid credentials).', {'error': str(e), 'host': host, 'port': int(port), 'username': username, 'use_tls': use_tls}, code=status.HTTP_422_UNPROCESSABLE_ENTITY)

        if svc == 'gmail_smtp':
            # Gmail SMTP preset: host/port are standard; require username + app password.
            x = cred.extra_data or {}
            username = (x.get('username') or '').strip()
            password = (cred.client_secret or '').strip()
            if not username or not password:
                return bad('Missing Gmail SMTP fields.', {'missing': [k for k in ['username', 'app_password'] if (k == 'username' and not username) or (k == 'app_password' and not password)]})
            try:
                import smtplib

                with smtplib.SMTP('smtp.gmail.com', 587, timeout=10) as server:
                    server.ehlo()
                    server.starttls()
                    server.ehlo()
                    server.login(username, password)
                return ok('Gmail SMTP login succeeded.', {'host': 'smtp.gmail.com', 'port': 587, 'username': username})
            except Exception as e:
                return bad('Gmail SMTP live verification failed (network or invalid credentials).', {'error': str(e), 'host': 'smtp.gmail.com', 'port': 587, 'username': username}, code=status.HTTP_422_UNPROCESSABLE_ENTITY)

        if svc == 'megasms':
            x = cred.extra_data or {}
            url = (x.get('url') or '').strip()
            sender = (x.get('sender') or '').strip()
            api_key = (cred.api_key or '').strip()
            missing = []
            if not url:
                missing.append('url')
            if not api_key:
                missing.append('api_key')
            if not sender:
                missing.append('sender')
            if missing:
                return bad('Missing MegaSMS fields.', {'missing': missing})
            return ok('MegaSMS fields present. Live verification depends on server internet access.')

        if svc == 'zapier_webhook':
            x = cred.extra_data or {}
            url = (x.get('url') or cred.client_id or '').strip()
            if not url:
                return bad('Missing webhook URL. Put it in Extra Fields -> url (or Client ID).')
            return ok('Webhook URL present.')

        if svc == 'openai':
            if not cred.api_key:
                return bad('Missing api_key for OpenAI.')
            base_url = (cred.extra_data or {}).get('base_url') if isinstance(cred.extra_data, dict) else None
            base_url = (base_url or 'https://api.openai.com').rstrip('/')
            try:
                r = requests.get(
                    base_url + '/v1/models',
                    headers={'Authorization': f'Bearer {cred.api_key}', 'Accept': 'application/json'},
                    timeout=6,
                )
                if r.status_code == 200:
                    return ok('OpenAI API reachable and key accepted.', {'base_url': base_url})
                return bad('OpenAI key rejected or API unreachable.', {'status_code': r.status_code, 'base_url': base_url}, code=status.HTTP_422_UNPROCESSABLE_ENTITY)
            except Exception as e:
                return bad('OpenAI live verification failed (network or invalid credentials).', {'error': str(e), 'base_url': base_url}, code=status.HTTP_422_UNPROCESSABLE_ENTITY)

        if svc == 'gemini':
            if not cred.api_key:
                return bad('Missing api_key for Gemini.')
            try:
                # List models endpoint (API key query param).
                url = 'https://generativelanguage.googleapis.com/v1beta/models'
                r = requests.get(url, params={'key': cred.api_key}, timeout=6)
                if r.status_code == 200:
                    return ok('Gemini API reachable and key accepted.', {})
                return bad('Gemini key rejected or API unreachable.', {'status_code': r.status_code}, code=status.HTTP_422_UNPROCESSABLE_ENTITY)
            except Exception as e:
                return bad('Gemini live verification failed (network or invalid credentials).', {'error': str(e)}, code=status.HTTP_422_UNPROCESSABLE_ENTITY)

        return ok('No verifier implemented for this service yet.')

    @action(detail=True, methods=['post'], url_path='send-test')
    def send_test(self, request, pk=None):
        """
        Best-effort "test send" for comm providers (SMTP/SMS/webhook).
        Payload depends on service:
          - gmail_smtp/email_smtp: { to_email }
          - megasms/twilio_sms: { to_number, message? }
          - zapier_webhook: { payload? }
        """
        cred = self.get_object()
        svc = cred.service_name

        if svc in ['gmail_smtp', 'email_smtp']:
            to_email = ((request.data or {}).get('to_email') or '').strip()
            if not to_email:
                return Response({'detail': 'to_email is required.'}, status=status.HTTP_400_BAD_REQUEST)
            try:
                import smtplib
                from email.message import EmailMessage

                x = cred.extra_data or {}
                host = (cred.client_id or '').strip() if svc == 'email_smtp' else 'smtp.gmail.com'
                port = x.get('port') if svc == 'email_smtp' else 587
                try:
                    port = int(port)
                except Exception:
                    port = 587
                username = (x.get('username') or '').strip()
                password = (cred.client_secret or '').strip()
                use_tls = True
                if svc == 'email_smtp' and str(x.get('use_tls') or 'true').lower() in ['0', 'false', 'no']:
                    use_tls = False

                if not username or not password or not host:
                    return Response({'detail': 'SMTP fields incomplete. Verify credential fields.'}, status=status.HTTP_400_BAD_REQUEST)

                msg = EmailMessage()
                msg['Subject'] = f'Test email ({svc})'
                msg['From'] = username
                msg['To'] = to_email
                msg.set_content('This is a test email from the School Management System SMTP credential checker.')

                with smtplib.SMTP(host, port, timeout=10) as s:
                    s.ehlo()
                    if use_tls:
                        s.starttls()
                        s.ehlo()
                    s.login(username, password)
                    s.send_message(msg)
                SecurityAuditLog.objects.create(user=request.user, event_type='API_CREDENTIAL_TEST_SENT', ip_address=get_client_ip(request), details=f'{svc}: test email sent to {to_email}.')
                return Response({'ok': True, 'detail': f'Test email sent to {to_email}.'}, status=status.HTTP_200_OK)
            except Exception as e:
                return Response({'ok': False, 'detail': f'Test email failed: {e}'}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)

        if svc in ['megasms', 'twilio_sms']:
            to_number = ((request.data or {}).get('to_number') or '').strip()
            message = ((request.data or {}).get('message') or '').strip() or 'Test SMS from School Management System.'
            if not to_number:
                return Response({'detail': 'to_number is required.'}, status=status.HTTP_400_BAD_REQUEST)
            try:
                if svc == 'twilio_sms':
                    # Use the existing helper (which prefers MegaSMS when configured globally).
                    ok = send_sms(to_number, message)
                    if not ok:
                        raise Exception('send_sms returned False')
                    SecurityAuditLog.objects.create(user=request.user, event_type='API_CREDENTIAL_TEST_SENT', ip_address=get_client_ip(request), details=f'{svc}: test SMS sent to {to_number}.')
                    return Response({'ok': True, 'detail': f'Test SMS queued to {to_number}.'}, status=status.HTTP_200_OK)

                x = cred.extra_data or {}
                url = (x.get('url') or '').strip()
                sender = (x.get('sender') or '').strip()
                api_key = (cred.api_key or '').strip()
                if not url or not sender or not api_key:
                    return Response({'detail': 'MegaSMS fields incomplete. Verify credential fields.'}, status=status.HTTP_400_BAD_REQUEST)

                payload = {"api_key": api_key, "to": to_number, "message": message, "sender": sender}
                fmt = (x.get('payload_format') or 'form').strip().lower()
                if fmt == 'json':
                    r = requests.post(url, json=payload, timeout=10)
                else:
                    r = requests.post(url, data=payload, timeout=10)
                if 200 <= int(r.status_code) < 300:
                    SecurityAuditLog.objects.create(user=request.user, event_type='API_CREDENTIAL_TEST_SENT', ip_address=get_client_ip(request), details=f'{svc}: test SMS sent to {to_number}.')
                    return Response({'ok': True, 'detail': f'Test SMS sent to {to_number}.', 'status_code': r.status_code}, status=status.HTTP_200_OK)
                return Response({'ok': False, 'detail': f'MegaSMS responded with {r.status_code}.', 'response': (r.text or '')[:500]}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
            except Exception as e:
                return Response({'ok': False, 'detail': f'Test SMS failed: {e}'}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)

        if svc == 'zapier_webhook':
            x = cred.extra_data or {}
            url = (x.get('url') or cred.client_id or '').strip()
            payload = (request.data or {}).get('payload') or {'event': 'test', 'ts': timezone.now().isoformat()}
            if not url:
                return Response({'detail': 'Webhook URL missing.'}, status=status.HTTP_400_BAD_REQUEST)
            try:
                r = requests.post(url, json=payload, timeout=10)
                if 200 <= int(r.status_code) < 300:
                    SecurityAuditLog.objects.create(user=request.user, event_type='API_CREDENTIAL_TEST_SENT', ip_address=get_client_ip(request), details=f'{svc}: test webhook posted.')
                    return Response({'ok': True, 'detail': 'Test webhook sent.', 'status_code': r.status_code}, status=status.HTTP_200_OK)
                return Response({'ok': False, 'detail': f'Webhook responded with {r.status_code}.', 'response': (r.text or '')[:500]}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
            except Exception as e:
                return Response({'ok': False, 'detail': f'Test webhook failed: {e}'}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)

        return Response({'detail': 'Test send not supported for this service.'}, status=status.HTTP_400_BAD_REQUEST)


class CommunicationCampaignViewSet(viewsets.ModelViewSet):
    queryset = CommunicationCampaign.objects.select_related(
        'document', 'school_class', 'student', 'created_by'
    ).prefetch_related('deliveries').all().order_by('-scheduled_for', '-id')
    serializer_class = CommunicationCampaignSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        qs = super().get_queryset()
        role = get_role(self.request.user)
        if role == 'teacher':
            return qs.filter(created_by=self.request.user)
        if role == 'bursar':
            return qs.filter(
                Q(created_by=self.request.user) |
                Q(document__library_scope__in=['all', 'bursar'])
            )
        if role == 'reception':
            return qs.filter(
                Q(created_by=self.request.user) |
                Q(document__library_scope__in=['all', 'reception', 'admin'])
            )
        if role == 'superadmin' or is_admin_role(role) or IsSuperUser().has_permission(self.request, self):
            return qs
        return qs.none()

    def perform_create(self, serializer):
        role = get_role(self.request.user)
        if role not in ['teacher', 'reception', 'bursar'] and not (role == 'superadmin' or is_admin_role(role) or IsSuperUser().has_permission(self.request, self)):
            raise PermissionDenied('Permission denied.')
        serializer.save(created_by=self.request.user)

    @action(detail=True, methods=['post'], url_path='run-now')
    def run_now(self, request, pk=None):
        campaign = self.get_object()
        role = get_role(request.user)
        if role not in ['teacher', 'reception', 'bursar'] and not (role == 'superadmin' or is_admin_role(role) or IsSuperUser().has_permission(request, self)):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        _run_campaign(campaign, request, actor=request.user)
        return Response(CommunicationCampaignSerializer(campaign).data)

    @action(detail=False, methods=['post'], url_path='run-due')
    def run_due(self, request):
        role = get_role(request.user)
        if role not in ['reception', 'bursar'] and not (role == 'superadmin' or is_admin_role(role) or IsSuperUser().has_permission(request, self)):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        now = timezone.now()
        due = self.get_queryset().filter(status='scheduled', scheduled_for__lte=now).order_by('scheduled_for')[:40]
        ran = 0
        for campaign in due:
            _run_campaign(campaign, request, actor=request.user)
            ran += 1
        return Response({'detail': f'Executed {ran} campaign(s).', 'ran': ran})

    @action(detail=True, methods=['get'], url_path='delivery-report')
    def delivery_report(self, request, pk=None):
        campaign = self.get_object()
        deliveries = campaign.deliveries.all().order_by('-updated_at')
        totals = {
            'total': deliveries.count(),
            'sent': deliveries.filter(status__in=['sent', 'opened', 'confirmed', 'replied']).count(),
            'failed': deliveries.filter(status='failed').count(),
            'retry_pending': deliveries.filter(status='retry_pending').count(),
            'skipped': deliveries.filter(status='skipped').count(),
            'opened': deliveries.filter(opened_at__isnull=False).count(),
            'confirmed': deliveries.filter(confirmed_at__isnull=False).count(),
            'replied': deliveries.filter(replied_at__isnull=False).count(),
        }
        return Response({
            'campaign': CommunicationCampaignSerializer(campaign).data,
            'totals': totals,
            'deliveries': CommunicationDeliverySerializer(deliveries[:300], many=True).data,
        })

    @action(detail=True, methods=['post'], url_path='cancel')
    def cancel(self, request, pk=None):
        campaign = self.get_object()
        if campaign.status in ['completed', 'partially_failed', 'cancelled']:
            return Response({'detail': f'Campaign already {campaign.status}.'}, status=status.HTTP_400_BAD_REQUEST)
        campaign.status = 'cancelled'
        campaign.finished_at = timezone.now()
        campaign.save(update_fields=['status', 'finished_at', 'updated_at'])
        pending = campaign.deliveries.filter(status__in=['pending', 'retry_pending'])
        pending.update(status='skipped', last_error='Campaign cancelled.')
        _refresh_campaign_summary(campaign)
        return Response(CommunicationCampaignSerializer(campaign).data)


class CommunicationDeliveryViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = CommunicationDelivery.objects.select_related('campaign', 'campaign__document', 'student', 'student__current_class').all().order_by('-id')
    serializer_class = CommunicationDeliverySerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        qs = super().get_queryset()
        role = get_role(self.request.user)
        if role == 'teacher':
            qs = qs.filter(campaign__created_by=self.request.user)
        elif role == 'bursar':
            qs = qs.filter(Q(campaign__created_by=self.request.user) | Q(campaign__document__library_scope__in=['all', 'bursar']))
        elif role == 'reception':
            qs = qs.filter(Q(campaign__created_by=self.request.user) | Q(campaign__document__library_scope__in=['all', 'reception', 'admin']))
        elif role == 'superadmin' or is_admin_role(role) or IsSuperUser().has_permission(self.request, self):
            pass
        else:
            return qs.none()

        channel = (self.request.query_params.get('channel') or '').strip().lower()
        status_v = (self.request.query_params.get('status') or '').strip().lower()
        campaign_id = (self.request.query_params.get('campaign') or '').strip()
        student_id = (self.request.query_params.get('student') or '').strip()
        class_id = (self.request.query_params.get('class_id') or '').strip()
        class_level = (self.request.query_params.get('class_level') or '').strip()
        q = (self.request.query_params.get('q') or '').strip()

        if channel:
            qs = qs.filter(channel__iexact=channel)
        if status_v:
            qs = qs.filter(status__iexact=status_v)
        if campaign_id.isdigit():
            qs = qs.filter(campaign_id=int(campaign_id))
        if student_id.isdigit():
            qs = qs.filter(student_id=int(student_id))
        if class_id.isdigit():
            qs = qs.filter(student__current_class_id=int(class_id))
        if class_level:
            qs = qs.filter(student__current_class__level__iexact=class_level)
        if q:
            qs = qs.filter(
                Q(recipient_name__icontains=q)
                | Q(recipient_email__icontains=q)
                | Q(recipient_phone__icontains=q)
                | Q(message_subject__icontains=q)
                | Q(student__student_id__icontains=q)
                | Q(student__first_name__icontains=q)
                | Q(student__last_name__icontains=q)
                | Q(campaign__document__title__icontains=q)
            )
        return qs

    def _can_manage_delivery(self, delivery):
        role = get_role(self.request.user)
        if role == 'superadmin' or is_admin_role(role) or IsSuperUser().has_permission(self.request, self):
            return True
        if role in ['bursar', 'reception']:
            return True
        if role == 'teacher':
            return getattr(delivery.campaign, 'created_by_id', None) == getattr(self.request.user, 'id', None)
        return False

    @action(detail=True, methods=['post'], url_path='retry')
    def retry(self, request, pk=None):
        delivery = self.get_object()
        if not self._can_manage_delivery(delivery):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        delivery.status = 'retry_pending'
        delivery.next_attempt_at = timezone.now()
        delivery.last_error = 'Retry requested manually.'
        delivery.save(update_fields=['status', 'next_attempt_at', 'last_error', 'updated_at'])
        _attempt_delivery(delivery, request, force=True)
        _refresh_campaign_summary(delivery.campaign)
        try:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='DELIVERY_RETRY',
                ip_address=get_client_ip(request),
                details=f'Communication delivery {delivery.id} retried manually.',
            )
        except Exception:
            pass
        return Response(CommunicationDeliverySerializer(delivery).data)

    @action(detail=True, methods=['post'], url_path='resend')
    def resend(self, request, pk=None):
        delivery = self.get_object()
        if not self._can_manage_delivery(delivery):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        duplicate = CommunicationDelivery.objects.create(
            campaign=delivery.campaign,
            student=delivery.student,
            recipient_name=delivery.recipient_name,
            recipient_email=delivery.recipient_email,
            recipient_phone=delivery.recipient_phone,
            channel=delivery.channel,
            message_subject=delivery.message_subject,
            message_body=delivery.message_body,
            status='pending',
        )
        _attempt_delivery(duplicate, request, force=True)
        _refresh_campaign_summary(delivery.campaign)
        try:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='DELIVERY_RESEND',
                ip_address=get_client_ip(request),
                details=f'Communication delivery {delivery.id} resent as {duplicate.id}.',
            )
        except Exception:
            pass
        return Response(CommunicationDeliverySerializer(duplicate).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['get', 'post'], url_path='acknowledge', authentication_classes=[], permission_classes=[permissions.AllowAny])
    def acknowledge(self, request):
        token = (request.query_params.get('token') or request.data.get('token') or '').strip()
        event = (request.query_params.get('event') or request.data.get('event') or 'opened').strip().lower()
        if not token:
            return Response({'detail': 'token is required.'}, status=status.HTTP_400_BAD_REQUEST)
        delivery = CommunicationDelivery.objects.filter(ack_token=token).first()
        if not delivery:
            return Response({'detail': 'Invalid token.'}, status=status.HTTP_404_NOT_FOUND)
        now = timezone.now()
        if event == 'opened':
            if not delivery.opened_at:
                delivery.opened_at = now
            if delivery.status == 'sent':
                delivery.status = 'opened'
        elif event == 'confirmed':
            if not delivery.confirmed_at:
                delivery.confirmed_at = now
            delivery.status = 'confirmed'
        elif event == 'replied':
            if not delivery.replied_at:
                delivery.replied_at = now
            delivery.status = 'replied'
        else:
            return Response({'detail': 'event must be opened, confirmed, or replied.'}, status=status.HTTP_400_BAD_REQUEST)
        delivery.save(update_fields=['opened_at', 'confirmed_at', 'replied_at', 'status', 'updated_at'])
        _refresh_campaign_summary(delivery.campaign)
        return Response({'detail': f'Acknowledgment recorded ({event}).'})


class UploadViewSet(viewsets.ViewSet): 
    permission_classes = [permissions.IsAuthenticated] 

    @action(detail=False, methods=['post'], url_path='image')
    def image(self, request):
        f = request.FILES.get('file')
        if not f:
            return Response({'detail': 'file is required.'}, status=status.HTTP_400_BAD_REQUEST)
        content_type = (getattr(f, 'content_type', '') or '').lower()
        if not content_type.startswith('image/'):
            return Response({'detail': 'Only image uploads are allowed.'}, status=status.HTTP_400_BAD_REQUEST)
        if f.size and f.size > 2 * 1024 * 1024:
            return Response({'detail': 'Max file size is 2MB.'}, status=status.HTTP_400_BAD_REQUEST)

        role = get_role(request.user)
        if not (IsSuperUser().has_permission(request, self) or is_admin_role(role) or role in ['reception', 'teacher']):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            raw_name = _validate_upload_filename(f.name)
            payload = f.read()
            detected_ext = _validate_image_upload_bytes(raw_name, payload)
            safe_ext = 'jpg' if detected_ext == 'jpeg' else detected_ext
            name = _storage_name_for_upload('uploads', raw_name, safe_ext)
            saved = default_storage.save(name, ContentFile(payload))
        except ValidationError as e:
            try:
                SecurityAuditLog.objects.create(
                    user=request.user,
                    event_type='UPLOAD_REJECTED',
                    ip_address=get_client_ip(request),
                    details=f'Image upload rejected for {getattr(f, "name", "unknown")}: {e}',
                )
            except Exception:
                pass
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'url': default_storage.url(saved)}) 

    @action(detail=False, methods=['post'], url_path='file')
    def file(self, request):
        """
        Upload a document (PDF/DOC/DOCX) for teacher exams and admin documents.
        """
        f = request.FILES.get('file')
        if not f:
            return Response({'detail': 'file is required.'}, status=status.HTTP_400_BAD_REQUEST)

        ct = (getattr(f, 'content_type', '') or '').lower()
        allowed = {
            'application/pdf',
            'application/msword',
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        }
        if ct not in allowed:
            return Response({'detail': 'Only PDF/DOC/DOCX uploads are allowed.'}, status=status.HTTP_400_BAD_REQUEST)
        if f.size and f.size > 10 * 1024 * 1024:
            return Response({'detail': 'Max file size is 10MB.'}, status=status.HTTP_400_BAD_REQUEST)

        role = get_role(request.user)
        if not (IsSuperUser().has_permission(request, self) or is_admin_role(role) or role in ['reception', 'teacher']):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            raw_name = _validate_upload_filename(f.name)
            ext = (raw_name.rsplit('.', 1)[-1] if '.' in raw_name else 'pdf').lower()
            safe_ext = ext if re.match(r'^[a-z0-9]{1,6}$', ext) else 'pdf'
            payload = f.read()
            _validate_document_upload_bytes(raw_name, payload, safe_ext)
            name = _storage_name_for_upload('uploads/docs', raw_name, safe_ext)
            saved = default_storage.save(name, ContentFile(payload))
        except ValidationError as e:
            try:
                SecurityAuditLog.objects.create(
                    user=request.user,
                    event_type='UPLOAD_REJECTED',
                    ip_address=get_client_ip(request),
                    details=f'Document upload rejected for {getattr(f, "name", "unknown")}: {e}',
                )
            except Exception:
                pass
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'url': default_storage.url(saved)}) 


class AIToolsViewSet(viewsets.ViewSet):
    """
    Teacher-only AI helper endpoints.
    Strictly limited to generating draft text for tests/exams/notes.
    """

    permission_classes = [permissions.IsAuthenticated]

    def _enabled(self) -> bool:
        v = get_system_setting('ai_tools_enabled', {'enabled': True})
        if isinstance(v, dict):
            return bool(v.get('enabled', True))
        return bool(v) if v is not None else True

    def _choose_cred(self):
        # Prefer OpenAI when available; fallback to Gemini.
        for svc in ['openai', 'gemini']:
            c = APICredential.objects.filter(service_name=svc, is_active=True, last_verify_ok=True).order_by('-updated_at').first()
            if c:
                return c
        return None

    @action(detail=False, methods=['post'], url_path='generate')
    def generate(self, request):
        if get_role(request.user) != 'teacher':
            return Response({'detail': 'Only teachers can use AI Tools.'}, status=status.HTTP_403_FORBIDDEN)
        if not self._enabled():
            return Response({'detail': 'AI Tools are disabled by Super Admin.'}, status=status.HTTP_403_FORBIDDEN)

        cred = self._choose_cred()
        if not cred:
            return Response({'detail': 'No verified AI credentials configured.'}, status=status.HTTP_400_BAD_REQUEST)

        kind = (request.data or {}).get('kind') or 'test'
        title = (request.data or {}).get('title') or ''
        instructions = (request.data or {}).get('instructions') or ''
        class_id = (request.data or {}).get('school_class')
        subject_id = (request.data or {}).get('subject')

        if not instructions.strip():
            return Response({'detail': 'instructions is required.'}, status=status.HTTP_400_BAD_REQUEST)

        school_class = SchoolClass.objects.filter(id=class_id).first() if str(class_id).isdigit() else None
        subject = Subject.objects.filter(id=subject_id).first() if str(subject_id).isdigit() else None

        safe_kind = kind if kind in ['test', 'exam', 'notes'] else 'test'
        safe_title = (title or '').strip() or f"{safe_kind.title()} Draft"

        # Guardrails: generate drafts only. No system actions, no student data processing.
        sys_prompt = (
            "You are a teacher assistant for a primary school in Uganda. "
            "Generate classroom materials only (tests, exams, notes). "
            "Do not include private data. Do not provide hacking/security advice. "
            "Output plain text only (no markdown)."
        )
        user_prompt = f"Kind: {safe_kind}\n"
        if school_class:
            user_prompt += f"Class: {school_class.level}\n"
        if subject:
            user_prompt += f"Subject: {subject.name}\n"
        user_prompt += f"Instructions: {instructions.strip()}\n"

        content = None
        extra = cred.extra_data if isinstance(cred.extra_data, dict) else {}

        try:
            if cred.service_name == 'openai':
                base_url = (extra.get('base_url') or 'https://api.openai.com').rstrip('/')
                model = extra.get('model') or 'gpt-4.1-mini'
                r = requests.post(
                    base_url + '/v1/chat/completions',
                    headers={'Authorization': f'Bearer {cred.api_key}', 'Content-Type': 'application/json'},
                    json={
                        'model': model,
                        'messages': [
                            {'role': 'system', 'content': sys_prompt},
                            {'role': 'user', 'content': user_prompt},
                        ],
                        'temperature': 0.4,
                    },
                    timeout=18,
                )
                if r.status_code != 200:
                    return Response({'detail': 'AI request failed.', 'status_code': r.status_code, 'body': r.text[:300]}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
                data = r.json()
                content = (((data.get('choices') or [{}])[0].get('message') or {}).get('content') or '').strip()
            elif cred.service_name == 'gemini':
                model = extra.get('model') or 'gemini-1.5-flash'
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                r = requests.post(
                    url,
                    params={'key': cred.api_key},
                    headers={'Content-Type': 'application/json'},
                    json={
                        'contents': [{'parts': [{'text': sys_prompt + "\n\n" + user_prompt}]}],
                        'generationConfig': {'temperature': 0.4},
                    },
                    timeout=18,
                )
                if r.status_code != 200:
                    return Response({'detail': 'AI request failed.', 'status_code': r.status_code, 'body': r.text[:300]}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
                data = r.json()
                content = ((((data.get('candidates') or [{}])[0].get('content') or {}).get('parts') or [{}])[0].get('text') or '').strip()
            else:
                return Response({'detail': 'Unsupported AI service.'}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({'detail': 'AI request error.', 'error': str(e)}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)

        if not content:
            return Response({'detail': 'AI returned empty content.'}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)

        doc = DocumentDraft.objects.create(
            created_by=request.user,
            kind=safe_kind,
            title=safe_title[:160],
            body=content,
            school_class=school_class,
            subject=subject,
            status='draft',
        )

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='AI_DRAFT_GENERATED',
            ip_address=get_client_ip(request),
            details=f'AI draft generated id={doc.id} svc={cred.service_name} kind={safe_kind}.',
        )

        return Response(DocumentDraftSerializer(doc).data, status=status.HTTP_201_CREATED)


class SecurityAdminViewSet(viewsets.ViewSet):
    @action(detail=False, methods=['get'], url_path='export-backup')
    def export_backup(self, request):
        settings_data = list(SystemSetting.objects.all().values('key', 'value'))
        classes_data = list(SchoolClass.objects.all().values('id', 'level', 'annual_fee', 'max_students_per_section'))
        subjects_data = list(Subject.objects.all().values('id', 'name', 'code', 'description'))
        terms_data = list(AcademicTerm.objects.all().values('id', 'academic_year', 'term_number', 'start_date', 'end_date'))

        backup = {
            'exported_at': timezone.now().isoformat(),
            'exported_by': request.user.username,
            'settings': settings_data,
            'classes': classes_data,
            'subjects': subjects_data,
            'terms': terms_data,
        }

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='SYSTEM_BACKUP_EXPORTED',
            ip_address=get_client_ip(request),
            details='Exported JSON system backup.',
        )
        return Response(backup, status=status.HTTP_200_OK)

    """
    Super Admin security dashboard endpoints.
    """
    permission_classes = [IsSuperUser]

    @action(detail=False, methods=['get'], url_path='overview')
    def overview(self, request):
        since = timezone.now() - timedelta(days=1)
        logs = SecurityAuditLog.objects.filter(timestamp__gte=since)
        by_type = {}
        for row in logs.values('event_type').annotate(c=Count('id')).order_by('-c')[:30]:
            by_type[row['event_type']] = row['c']

        active_sessions = UserSession.objects.filter(is_active=True).count()
        failed = SecurityAuditLog.objects.filter(timestamp__gte=since, event_type__in=['LOGIN_FAILURE', 'LOGIN_RATE_LIMITED']).count()

        return Response({
            'since': since.isoformat(),
            'active_sessions': active_sessions,
            'failed_logins_24h': failed,
            'events_24h': by_type,
        })

    @action(detail=False, methods=['get'], url_path='active-sessions')
    def active_sessions(self, request):
        qs = UserSession.objects.select_related('user').filter(is_active=True).order_by('-login_time')[:200]
        rows = []
        for s in qs:
            rows.append({
                'id': s.id,
                'session_key': s.session_key,
                'user_id': s.user_id,
                'username': getattr(s.user, 'username', None),
                'login_time': s.login_time,
                'ip_address': s.ip_address,
                'user_agent': s.user_agent,
            })
        return Response(rows)

    @action(detail=False, methods=['post'], url_path='terminate-session')
    def terminate_session(self, request):
        session_key = (request.data.get('session_key') or '').strip()
        if not session_key:
            return Response({'detail': 'session_key is required.'}, status=status.HTTP_400_BAD_REQUEST)

        # Mark our tracking row inactive.
        UserSession.objects.filter(session_key=session_key, is_active=True).update(is_active=False, logout_time=timezone.now())
        # Remove Django session so it becomes invalid immediately.
        Session.objects.filter(session_key=session_key).delete()

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='SESSION_TERMINATED',
            ip_address=get_client_ip(request),
            details=f'Terminated session_key={session_key}.',
        )
        return Response({'detail': 'Session terminated.'})

    @action(detail=False, methods=['post'], url_path='terminate-user-sessions')
    def terminate_user_sessions(self, request):
        user_id = request.data.get('user_id')
        if not user_id:
            return Response({'detail': 'user_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
        keys = list(UserSession.objects.filter(user_id=user_id, is_active=True).values_list('session_key', flat=True))
        UserSession.objects.filter(user_id=user_id, is_active=True).update(is_active=False, logout_time=timezone.now())
        Session.objects.filter(session_key__in=keys).delete()
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='USER_SESSIONS_TERMINATED',
            ip_address=get_client_ip(request),
            details=f'Terminated {len(keys)} sessions for user_id={user_id}.',
        )
        return Response({'detail': f'Terminated {len(keys)} sessions.'})

    @action(detail=False, methods=['post'], url_path='disable-user')
    def disable_user(self, request):
        user_id = request.data.get('user_id')
        if not user_id:
            return Response({'detail': 'user_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
        u = User.objects.filter(id=user_id).first()
        if not u:
            return Response({'detail': 'User not found.'}, status=status.HTTP_404_NOT_FOUND)
        if u == request.user:
            return Response({'detail': 'You cannot disable your own account.'}, status=status.HTTP_400_BAD_REQUEST)
        u.is_active = False
        u.save(update_fields=['is_active'])
        # Also kill sessions.
        keys = list(UserSession.objects.filter(user=u, is_active=True).values_list('session_key', flat=True))
        UserSession.objects.filter(user=u, is_active=True).update(is_active=False, logout_time=timezone.now())
        Session.objects.filter(session_key__in=keys).delete()
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='USER_DISABLED',
            ip_address=get_client_ip(request),
            details=f'Disabled user {u.username} and terminated {len(keys)} sessions.',
        )
        return Response({'detail': f'User {u.username} disabled.'})


class EventViewSet(viewsets.ModelViewSet):
    queryset = Event.objects.all().order_by('-start_date', '-created_at')
    serializer_class = EventSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [permissions.IsAuthenticated()]
        role = get_role(self.request.user)
        if role == 'superadmin' or is_admin_role(role) or role == 'reception':
            return [permissions.IsAuthenticated()]
        return [permissions.IsAdminUser()]

    def get_queryset(self):
        qs = super().get_queryset()
        role = get_role(self.request.user)
        include_past = _truthy(self.request.query_params.get('include_past'))
        today = timezone.localdate()

        # Default: hide past events for everyone (staff can opt-in with include_past=1).
        if not include_past:
            qs = qs.filter(
                Q(end_date__gte=today) | (Q(end_date__isnull=True) & Q(start_date__gte=today))
            )

        is_staff = (role == 'superadmin' or is_admin_role(role) or role in ['reception', 'bursar'])
        if is_staff:
            return qs
        return qs.filter(is_published=True)

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        role = get_role(request.user)
        data = EventSerializer(qs, many=True).data
        # SQLite JSONField filtering can be limited; do audience filtering in Python.
        if role and not (role == 'superadmin' or is_admin_role(role) or role in ['reception', 'bursar']):
            def ok(ev):
                aud = ev.get('audience_roles') or []
                return (len(aud) == 0) or (role in aud)
            data = [ev for ev in data if ok(ev)]
        return Response(data)

    def perform_create(self, serializer):
        start_date = serializer.validated_data.get('start_date')
        end_date = serializer.validated_data.get('end_date') or start_date
        _require_term_window(start_date=start_date, end_date=end_date, allow_holiday_break=True, label='start_date')
        obj = serializer.save(created_by=self.request.user)
        # Notify audience roles (or all users if no roles selected).
        try:
            aud = obj.audience_roles or []
            roles = aud if aud else (['superadmin', 'reception', 'bursar'] + ADMIN_ROLE_LIST + ['teacher', 'parent', 'student'])
            notify_roles(
                roles,
                category='events',
                title='New event posted',
                message=f"{obj.title} ({obj.start_date}{' to ' + str(obj.end_date) if obj.end_date else ''})",
                link_page='events',
                link_object_id=obj.id,
            )
        except Exception:
            pass

    def perform_update(self, serializer):
        start_date = serializer.validated_data.get('start_date', serializer.instance.start_date)
        end_date = serializer.validated_data.get('end_date', serializer.instance.end_date) or start_date
        _require_term_window(start_date=start_date, end_date=end_date, allow_holiday_break=True, label='start_date')
        obj = serializer.save()
        try:
            aud = obj.audience_roles or []
            roles = aud if aud else (['superadmin', 'reception', 'bursar'] + ADMIN_ROLE_LIST + ['teacher', 'parent', 'student'])
            notify_roles(
                roles,
                category='events',
                title='Event updated',
                message=f"{obj.title}",
                link_page='events',
                link_object_id=obj.id,
            )
        except Exception:
            pass

    @action(detail=False, methods=['post'], url_path='from-template')
    def from_template(self, request):
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or role == 'reception'):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        template_id = (request.data.get('template_id') or request.data.get('document_template') or '')
        if not str(template_id).isdigit():
            return Response({'detail': 'template_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
        template = DocumentDraft.objects.filter(id=int(template_id)).first()
        if not template:
            return Response({'detail': 'Template not found.'}, status=status.HTTP_404_NOT_FOUND)
        if not _role_matches_library_scope(role, template.library_scope):
            return Response({'detail': 'Template library scope does not allow this role.'}, status=status.HTTP_403_FORBIDDEN)

        start_date = (request.data.get('start_date') or '').strip()
        if not start_date:
            return Response({'detail': 'start_date is required.'}, status=status.HTTP_400_BAD_REQUEST)
        end_date = (request.data.get('end_date') or '').strip() or None

        mapping = {
            'today': timezone.localdate().isoformat(),
            'start_date': start_date,
            'end_date': end_date or '',
            'school_name': (get_system_setting('school_branding', {}) or {}).get('school_name', 'Bitende Junior School'),
        }
        title = (request.data.get('title') or '').strip() or _safe_format_template(template.title, mapping)
        description = (request.data.get('description') or '').strip() or rich_text_to_plain_text(
            _compose_document_body(template, mapping, _safe_format_template(template.body, mapping))
        )
        obj = Event.objects.create(
            title=title,
            description=description,
            start_date=start_date,
            end_date=end_date,
            image_url=(request.data.get('image_url') or '').strip() or None,
            audience_roles=request.data.get('audience_roles') or [],
            is_published=bool(request.data.get('is_published', True)),
            created_by=request.user,
        )
        return Response(EventSerializer(obj).data, status=status.HTTP_201_CREATED)


class SystemSettingViewSet(viewsets.ModelViewSet):
    queryset = SystemSetting.objects.all().order_by('key')
    serializer_class = SystemSettingSerializer
    permission_classes = [IsSuperUser]

    @action(detail=False, methods=['post'], url_path='bulk')
    def bulk(self, request):
        """
        Upsert multiple settings in one request.
        Payload: { "items": [ {"key":"...", "value": ...}, ... ] }
        """
        items = request.data.get('items') or []
        if not isinstance(items, list):
            return Response({'detail': 'items must be a list.'}, status=status.HTTP_400_BAD_REQUEST)
        out = []
        for it in items:
            k = (it.get('key') or '').strip()
            if not k:
                continue
            v = it.get('value')
            obj, _ = SystemSetting.objects.update_or_create(key=k, defaults={'value': v})
            cache.delete(f"sysset:{k}")
            out.append(SystemSettingSerializer(obj).data)
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='SYSTEM_SETTINGS_UPDATED',
            ip_address=get_client_ip(request),
            details=f'Updated {len(out)} system settings.',
        )
        return Response(out, status=status.HTTP_200_OK)


class NotificationViewSet(viewsets.ModelViewSet):
    queryset = Notification.objects.all().order_by('-created_at')
    serializer_class = NotificationSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        qs = super().get_queryset().filter(user=self.request.user).select_related('student', 'school_class')
        cat = (self.request.query_params.get('category') or '').strip()
        unread = (self.request.query_params.get('unread') or '').strip().lower()
        student_q = (self.request.query_params.get('student') or '').strip()
        class_q = (self.request.query_params.get('class_id') or '').strip()
        q = (self.request.query_params.get('q') or '').strip()
        if cat:
            qs = qs.filter(category=cat)
        if unread in ('1', 'true', 'yes'):
            qs = qs.filter(is_read=False)
        if student_q.isdigit():
            qs = qs.filter(student_id=int(student_q))
        if class_q.isdigit():
            qs = qs.filter(school_class_id=int(class_q))
        if q:
            qs = qs.filter(
                Q(title__icontains=q)
                | Q(message__icontains=q)
                | Q(student__student_id__icontains=q)
                | Q(student__first_name__icontains=q)
                | Q(student__last_name__icontains=q)
                | Q(school_class__level__icontains=q)
            )
        return qs

    @action(detail=False, methods=['get'], url_path='summary')
    def summary(self, request):
        qs = self.get_queryset()
        by_category = {
            row['category']: row['total']
            for row in qs.values('category').annotate(total=Count('id'))
        }
        unread_count = qs.filter(is_read=False).count()
        class_rows = []
        for row in (
            qs.filter(school_class__isnull=False)
            .values('school_class_id', 'school_class__level')
            .annotate(total=Count('id'))
            .order_by('school_class__level')[:12]
        ):
            class_rows.append({
                'class_id': row['school_class_id'],
                'class_level': row['school_class__level'],
                'total': row['total'],
            })
        return Response({
            'total': qs.count(),
            'unread_count': unread_count,
            'by_category': by_category,
            'by_class': class_rows,
        })

    def perform_create(self, serializer):
        # Do not allow clients to create notifications (prevents abuse).
        raise PermissionDenied("Notifications are system-generated.")

    @action(detail=True, methods=['post'], url_path='mark-read')
    def mark_read(self, request, pk=None):
        n = self.get_object()
        if not n.is_read:
            n.is_read = True
            n.read_at = timezone.now()
            n.save(update_fields=['is_read', 'read_at'])
        return Response(NotificationSerializer(n).data)

    @action(detail=False, methods=['post'], url_path='mark-all-read')
    def mark_all_read(self, request):
        now = timezone.now()
        Notification.objects.filter(user=request.user, is_read=False).update(is_read=True, read_at=now)
        return Response({'detail': 'All notifications marked read.'})


class AnnouncementViewSet(viewsets.ModelViewSet):
    queryset = Announcement.objects.all().order_by('-is_pinned', '-created_at')
    serializer_class = AnnouncementSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [permissions.IsAuthenticated()]
        role = get_role(self.request.user)
        if role == 'superadmin' or is_admin_role(role) or role == 'reception':
            return [permissions.IsAuthenticated()]
        return [permissions.IsAdminUser()]

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        role = get_role(request.user)
        data = AnnouncementSerializer(qs, many=True).data

        is_staff = (role == 'superadmin' or is_admin_role(role) or role in ['reception', 'bursar'])
        include_archived = is_staff and _truthy(request.query_params.get('include_archived'))
        include_expired = is_staff and _truthy(request.query_params.get('include_expired'))
        now = timezone.now()

        def audience_ok(a):
            aud = a.get('audience_roles') or []
            return (len(aud) == 0) or (role in aud)

        def active_ok(a):
            if (not include_archived) and a.get('is_archived'):
                return False
            exp = a.get('expires_at')
            if (not include_expired) and exp:
                try:
                    # DRF default ISO format.
                    if datetime.fromisoformat(str(exp).replace('Z', '+00:00')) <= now:
                        return False
                except Exception:
                    # If parsing fails, don't hide it unexpectedly.
                    pass
            return True

        if not is_staff:
            data = [a for a in data if a.get('is_published') and audience_ok(a) and active_ok(a)]
        else:
            # Staff (authors/admins) manage announcements for every audience, so
            # they see all of them — audience filtering would hide the very
            # announcements they just created for parents/teachers.
            data = [a for a in data if active_ok(a)]

        return Response(data)

    def perform_create(self, serializer):
        obj = serializer.save(created_by=self.request.user)
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='ANNOUNCEMENT_CREATED',
            ip_address=get_client_ip(self.request),
            details=f'Announcement created: {obj.title}',
        )
        try:
            aud = obj.audience_roles or []
            roles = aud if aud else (['superadmin', 'reception', 'bursar'] + ADMIN_ROLE_LIST + ['teacher', 'parent', 'student'])
            notify_roles(
                roles,
                category='system',
                title='New announcement',
                message=obj.title,
                link_page='announcements',
                link_object_id=obj.id,
            )
        except Exception:
            pass

    def perform_update(self, serializer):
        obj = serializer.save()
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='ANNOUNCEMENT_UPDATED',
            ip_address=get_client_ip(self.request),
            details=f'Announcement updated: {obj.title}',
        )
        try:
            aud = obj.audience_roles or []
            roles = aud if aud else (['superadmin', 'reception', 'bursar'] + ADMIN_ROLE_LIST + ['teacher', 'parent', 'student'])
            notify_roles(
                roles,
                category='system',
                title='Announcement updated',
                message=obj.title,
                link_page='announcements',
                link_object_id=obj.id,
            )
        except Exception:
            pass

    @action(detail=False, methods=['post'], url_path='from-template')
    def from_template(self, request):
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or role == 'reception'):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        template_id = (request.data.get('template_id') or request.data.get('document_template') or '')
        if not str(template_id).isdigit():
            return Response({'detail': 'template_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
        template = DocumentDraft.objects.filter(id=int(template_id)).first()
        if not template:
            return Response({'detail': 'Template not found.'}, status=status.HTTP_404_NOT_FOUND)
        if not _role_matches_library_scope(role, template.library_scope):
            return Response({'detail': 'Template library scope does not allow this role.'}, status=status.HTTP_403_FORBIDDEN)

        mapping = {
            'today': timezone.localdate().isoformat(),
            'school_name': (get_system_setting('school_branding', {}) or {}).get('school_name', 'Bitende Junior School'),
        }
        title = (request.data.get('title') or '').strip() or _safe_format_template(template.title, mapping)
        body = (request.data.get('body') or '').strip() or _compose_document_body(template, mapping, _safe_format_template(template.body, mapping))
        body = sanitize_rich_text_html(body)
        if not body:
            return Response({'detail': 'Announcement body is required.'}, status=status.HTTP_400_BAD_REQUEST)
        obj = Announcement.objects.create(
            title=title,
            body=body,
            image_url=(request.data.get('image_url') or '').strip() or None,
            audience_roles=request.data.get('audience_roles') or [],
            is_published=bool(request.data.get('is_published', True)),
            is_pinned=bool(request.data.get('is_pinned', False)),
            expires_at=request.data.get('expires_at') or None,
            created_by=request.user,
        )
        return Response(AnnouncementSerializer(obj).data, status=status.HTTP_201_CREATED)


class ChatMessageViewSet(viewsets.ModelViewSet):
    queryset = ChatMessage.objects.select_related('sender', 'sender__profile', 'recipient', 'recipient__profile').all()
    serializer_class = ChatMessageSerializer
    permission_classes = [permissions.IsAuthenticated]

    def dispatch(self, request, *args, **kwargs):
        """Return a safe, actionable response if chat storage is temporarily unavailable."""
        try:
            return super().dispatch(request, *args, **kwargs)
        except OperationalError:
            logger.exception("Chat API database operation failed")
            return Response(
                {
                    'detail': 'Chat is temporarily unavailable because its storage is not ready. Please try again shortly. If the problem continues, contact the system administrator.',
                    'code': 'chat_storage_unavailable',
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        room = (self.request.query_params.get('room') or '').strip()
        recipient_id = (self.request.query_params.get('recipient') or '').strip()

        if room:
            # No room-membership model exists yet, so scope room reads to participants.
            return qs.filter(room=room).filter(Q(sender=user) | Q(recipient=user)).order_by('created_at')
        if recipient_id.isdigit():
            other_id = int(recipient_id)
            return qs.filter(
                (Q(sender=user) & Q(recipient_id=other_id)) |
                (Q(sender_id=other_id) & Q(recipient=user))
            )
        return qs.filter(Q(sender=user) | Q(recipient=user)).order_by('-created_at')[:100]

    def perform_create(self, serializer):
        msg = serializer.save(sender=self.request.user)
        if msg.recipient:
            try:
                notify_user(
                    msg.recipient,
                    category='system',
                    title=f"New chat message from {self.request.user.first_name or self.request.user.username}",
                    message=msg.message[:100],
                    link_page='chat',
                    meta={'chat_message_id': msg.id, 'sender_id': self.request.user.id},
                )
            except Exception:
                pass

    @action(detail=False, methods=['post'], url_path='mark-read')
    def mark_read(self, request):
        sender_id = request.data.get('sender_id')
        if not str(sender_id or '').isdigit():
            return Response({'detail': 'sender_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
        updated = ChatMessage.objects.filter(
            sender_id=int(sender_id), recipient=request.user, is_read=False
        ).update(is_read=True, read_at=timezone.now())
        return Response({'updated': updated}, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='contacts')
    def contacts(self, request):
        user = request.user
        role = get_role(user)
        users = User.objects.select_related('profile').filter(is_active=True).exclude(id=user.id)
        if role == 'parent':
            users = users.filter(profile__role__in=[
                'teacher', 'admin', 'superadmin', 'director', 'headteacher',
                'deputy', 'dos', 'bursar', 'reception',
            ])
        elif role == 'student':
            users = users.filter(profile__role__in=[
                'teacher', 'admin', 'superadmin', 'director', 'headteacher', 'deputy', 'dos',
            ])

        data = []
        for u in users.order_by('first_name', 'last_name', 'username')[:100]:
            name = f"{u.first_name} {u.last_name}".strip() or u.username
            data.append({
                'id': u.id,
                'username': u.username,
                'name': name,
                'role': getattr(getattr(u, 'profile', None), 'role', 'user'),
            })
        return Response(data)

