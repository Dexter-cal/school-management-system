"""Bitende SMS viewsets: auth_users (split from the former monolithic views.py)."""
from .common import *  # noqa: F401,F403  (helpers, constants, permission classes)
from .common import (  # explicit imports for names used below
    ADMIN_ROLE_LIST,
    IsSuperUser,
    _get_handover_payload,
    _issue_handover_token,
    _recommended_username,
    _send_staff_portal_bundle,
    _truthy,
    _unique_username,
    can_manage_passwords,
    can_reset_user_password,
    get_client_ip,
    get_role,
    get_user_agent,
    is_admin_role,
    notify_roles,
    notify_user,
    resolve_user_and_profile,
)

__all__ = ['AuthViewSet', 'UserViewSet']


class UserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    permission_classes = [IsSuperUser]

    @action(detail=False, methods=['get'], url_path='staff-brief',
            permission_classes=[permissions.IsAuthenticated])
    def staff_brief(self, request):
        """Lightweight directory (id, username, name only) for any signed-in
        staff role. Powers "received by" pickers on finance pages without
        exposing the full user directory (emails, phones, roles) to bursars."""
        qs = (User.objects.filter(is_active=True)
              .order_by('first_name', 'last_name', 'username'))
        data = []
        for u in qs[:300]:
            name = f"{u.first_name} {u.last_name}".strip() or u.username
            data.append({'id': u.id, 'username': u.username, 'name': name})
        return Response(data)

    def create(self, request, *args, **kwargs):
        role = request.data.get('role', 'admin')
        username = (request.data.get('username') or '').strip()
        password_mode = (request.data.get('password_mode') or '').strip().lower()
        auto_password = _truthy(request.data.get('auto_password')) or password_mode == 'auto'
        password = request.data.get('password')
        first_name = (request.data.get('first_name') or '').strip()
        last_name = (request.data.get('last_name') or '').strip()
        # Normalize optional contact fields: never store empty string into unique columns.
        phone_number = (request.data.get('phone_number') or '').strip() or None
        email_address = (request.data.get('email_address') or '').strip().lower() or None

        if email_address:
            try:
                validate_email(email_address)
            except ValidationError:
                return Response({'detail': 'Enter a valid email address.'}, status=status.HTTP_400_BAD_REQUEST)

        if phone_number:
            try:
                validate_phone_number(phone_number)
            except ValidationError as e:
                return Response({'detail': str(e.message if hasattr(e, 'message') else e)}, status=status.HTTP_400_BAD_REQUEST)

        if not username:
            if role == 'parent' and phone_number:
                username = phone_number
            else:
                username = _unique_username(
                    _recommended_username(first_name=first_name, last_name=last_name, role=role),
                    fallback=role or 'user',
                )

        generated_password = None
        if auto_password:
            generated_password = generate_random_password(12)
            password = generated_password
        else:
            if password is None or str(password).strip() == '':
                return Response({'detail': 'password is required (or choose auto-generate).'}, status=status.HTTP_400_BAD_REQUEST)
            password = str(password)
            try:
                validate_password(password)
            except ValidationError as e:
                return Response({'detail': 'Password does not meet security requirements.', 'errors': list(e.messages)}, status=status.HTTP_400_BAD_REQUEST)

        # Pre-check common uniqueness conflicts (still keep IntegrityError catch for races).
        if User.objects.filter(username=username).exists():
            return Response({'detail': 'Username already exists.'}, status=status.HTTP_400_BAD_REQUEST)
        if email_address and UserProfile.objects.filter(email_address=email_address).exists():
            return Response({'detail': 'Email address already in use.'}, status=status.HTTP_400_BAD_REQUEST)
        if phone_number and UserProfile.objects.filter(phone_number=phone_number).exists():
            return Response({'detail': 'Phone number already in use.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            login_url = request.build_absolute_uri('/')
            with transaction.atomic():
                user = User.objects.create_user(
                    username=username,
                    password=password,
                    first_name=first_name,
                    last_name=last_name,
                )
                UserProfile.objects.create(
                    user=user,
                    role=role,
                    avatar=(first_name[:2] if first_name else username[:2]).upper(),
                    phone_number=phone_number,
                    email_address=email_address,
                    must_change_password=True,
                )

                # Handover token + persistent print queue (Reception).
                handover = None
                final_password = password
                token = _issue_handover_token('user', user.id, {
                    'staff_name': f"{first_name} {last_name}".strip() or username,
                    'role': role,
                    'username': username,
                    'password': final_password,
                    'login_url': login_url,
                })
                handover = {
                    'token': token,
                    'expires_minutes': 15,
                    'print_credentials_url': f"/api/users/{user.id}/print-credentials/?token={token}",
                }
                try:
                    PrintQueueItem.objects.create(
                        kind='staff_credentials',
                        status='queued',
                        title=f"Staff credentials: {first_name} {last_name}".strip() or f"Staff credentials: {username}",
                        payload={
                            'staff_name': f"{first_name} {last_name}".strip() or username,
                            'role': role,
                            'username': username,
                            'password': final_password,
                            'login_url': login_url,
                        },
                        is_sensitive=True,
                        expires_at=timezone.now() + timedelta(hours=24),
                        requested_by=request.user,
                    )
                except Exception as e:
                    SecurityAuditLog.objects.create(
                        user=request.user,
                        event_type='PRINTQ_ENQUEUE_FAILED',
                        ip_address=get_client_ip(request),
                        details=f'Failed to enqueue staff credentials for user_id={user.id}: {e}',
                    )

                SecurityAuditLog.objects.create(
                    user=user,
                    event_type='USER_CREATED',
                    ip_address=get_client_ip(request),
                    details=f'User {username} created with role {role}',
                )
        except IntegrityError as e:
            msg = str(e).lower()
            if 'userprofile.email_address' in msg:
                return Response({'detail': 'Email address already in use.'}, status=status.HTTP_400_BAD_REQUEST)
            if 'userprofile.phone_number' in msg:
                return Response({'detail': 'Phone number already in use.'}, status=status.HTTP_400_BAD_REQUEST)
            if 'auth_user.username' in msg or 'username' in msg:
                return Response({'detail': 'Username already exists.'}, status=status.HTTP_400_BAD_REQUEST)
            raise

        role_label = (role or 'staff').replace('_', ' ').title()
        _, delivery = _send_staff_portal_bundle(
            request,
            display_name=f"{first_name} {last_name}".strip() or username,
            role_label=role_label,
            username=username,
            password=password,
            email=email_address,
            phone=phone_number,
            subject='Your Bitende Junior School login details',
            mode_label='Account setup',
        )
        if delivery['email_sent']:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='CREDENTIALS_EMAIL_SENT',
                ip_address=get_client_ip(request),
                details=f'Staff credentials email sent to {email_address} for {username}.',
            )
        elif delivery['email_attempted']:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='CREDENTIALS_EMAIL_FAILED',
                ip_address=get_client_ip(request),
                details=f'Failed to send staff credentials email to {email_address} for {username}.',
            )
        if delivery['sms_sent']:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='CREDENTIALS_SMS_SENT',
                ip_address=get_client_ip(request),
                details=f'Staff credentials SMS sent to {phone_number} for {username}.',
            )
        elif delivery['sms_attempted']:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='CREDENTIALS_SMS_FAILED',
                ip_address=get_client_ip(request),
                details=f'Failed to send staff credentials SMS to {phone_number} for {username}.',
            )

        try:
            notify_roles(
                list(dict.fromkeys(['superadmin'] + ADMIN_ROLE_LIST)),
                category='system',
                title='Staff account created',
                message=f'{role_label}: {first_name} {last_name}'.strip(': ') + f' ({username}) is ready.',
                link_page='users',
                link_object_id=user.id,
                meta={'user_id': user.id, 'role': role, 'username': username},
                event_key=f'user_created:{user.id}',
            )
            notify_user(
                user,
                category='system',
                title='Your staff account is ready',
                message='An administrator created your portal account. Sign in with the issued credentials and change your password immediately.',
                link_page='dashboard',
                link_object_id=user.id,
                meta={'role': role, 'username': username},
                force=True,
                event_key=f'user_account_ready:{user.id}',
            )
        except Exception:
            pass

        data = dict(UserSerializer(user).data)
        if generated_password:
            data['_initial_password'] = generated_password
        data['credentials'] = {
            'username': username,
            'temp_password': password,
            'email_address': email_address,
            'phone_number': phone_number,
        }
        data['delivery'] = delivery
        data['handover'] = handover
        return Response(data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'], url_path='print-credentials')
    def print_credentials(self, request, pk=None):
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or role in ['reception'] or request.user.is_superuser):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        user = self.get_object()
        token = request.query_params.get('token')
        payload = _get_handover_payload('user', user.id, token)
        if not payload:
            return Response({'detail': 'Handover token missing or expired. Re-generate credentials to print.'}, status=status.HTTP_400_BAD_REQUEST)
        pdf_buffer = generate_staff_credential_pdf(
            payload.get('staff_name'),
            payload.get('role'),
            payload.get('username') or user.username,
            payload.get('password'),
            payload.get('login_url') or request.build_absolute_uri('/'),
        )
        fn = f"staff_credentials_{user.username}.pdf"
        return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf')

    @action(detail=True, methods=['post'], url_path='reset-password', permission_classes=[permissions.IsAuthenticated])
    def reset_password(self, request, pk=None):
        """
        Superadmin, headteacher, or DOS can reset a staff user's password (manual or auto-generated),
        return a short-lived handover token for printing credentials, and enqueue a sensitive print item.
        """
        if not can_manage_passwords(request.user):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        user = self.get_object()
        if not can_reset_user_password(request.user, user):
            return Response({'detail': 'Only a superuser can reset a privileged account.'}, status=status.HTTP_403_FORBIDDEN)
        data = request.data or {}
        password_mode = (data.get('password_mode') or '').strip().lower()
        auto_password = _truthy(data.get('auto_password')) or password_mode == 'auto'
        new_password = data.get('password')

        if auto_password:
            new_password = generate_random_password(12)
        else:
            if new_password is None or str(new_password).strip() == '':
                return Response({'detail': 'password is required (or choose auto-generate).'}, status=status.HTTP_400_BAD_REQUEST)
            new_password = str(new_password)
            try:
                validate_password(new_password, user=user)
            except ValidationError as e:
                return Response({'detail': 'Password does not meet security requirements.', 'errors': list(e.messages)}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            user.set_password(new_password)
            user.save(update_fields=['password'])
            UserProfile.objects.update_or_create(user=user, defaults={'must_change_password': True})

        login_url = request.build_absolute_uri('/')
        token = _issue_handover_token('user', user.id, {
            'staff_name': f"{user.first_name} {user.last_name}".strip() or user.username,
            'role': (getattr(getattr(user, 'profile', None), 'role', None) or '').strip() or 'staff',
            'username': user.username,
            'password': new_password,
            'login_url': login_url,
        })
        try:
            PrintQueueItem.objects.create(
                kind='staff_credentials',
                status='queued',
                title=f"Staff credentials: {user.first_name} {user.last_name}".strip() or f"Staff credentials: {user.username}",
                payload={
                    'staff_name': f"{user.first_name} {user.last_name}".strip() or user.username,
                    'role': (getattr(getattr(user, 'profile', None), 'role', None) or '').strip() or 'staff',
                    'username': user.username,
                    'password': new_password,
                    'login_url': login_url,
                },
                is_sensitive=True,
                expires_at=timezone.now() + timedelta(hours=24),
                requested_by=request.user,
            )
        except Exception as e:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='PRINTQ_ENQUEUE_FAILED',
                ip_address=get_client_ip(request),
                details=f'Failed to enqueue staff credentials for user_id={user.id} (reset): {e}',
            )

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='USER_PASSWORD_RESET',
            ip_address=get_client_ip(request),
            details=f'Password reset for {user.username} by {request.user.username}.',
        )

        role_label = (getattr(getattr(user, 'profile', None), 'role', None) or 'staff').replace('_', ' ').title()
        _, delivery = _send_staff_portal_bundle(
            request,
            display_name=f"{user.first_name} {user.last_name}".strip() or user.username,
            role_label=role_label,
            username=user.username,
            password=new_password,
            email=(getattr(getattr(user, 'profile', None), 'email_address', None) or user.email or None),
            phone=getattr(getattr(user, 'profile', None), 'phone_number', None),
            subject='Your Bitende Junior School login details',
            mode_label='Password reset',
        )
        if delivery['email_sent']:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='CREDENTIALS_EMAIL_SENT',
                ip_address=get_client_ip(request),
                details=f'Staff reset credentials email sent to {user.username}.',
            )
        elif delivery['email_attempted']:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='CREDENTIALS_EMAIL_FAILED',
                ip_address=get_client_ip(request),
                details=f'Failed to send staff reset credentials email for {user.username}.',
            )
        if delivery['sms_sent']:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='CREDENTIALS_SMS_SENT',
                ip_address=get_client_ip(request),
                details=f'Staff reset credentials SMS sent for {user.username}.',
            )
        elif delivery['sms_attempted']:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='CREDENTIALS_SMS_FAILED',
                ip_address=get_client_ip(request),
                details=f'Failed to send staff reset credentials SMS for {user.username}.',
            )

        try:
            notify_user(
                user,
                category='security',
                title='Password reset completed',
                message='Your portal password was reset by an administrator. Use the latest temporary password and change it after signing in.',
                link_page='dashboard',
                link_object_id=user.id,
                meta={'username': user.username},
                force=True,
                event_key=f'user_password_reset:{user.id}',
            )
        except Exception:
            pass

        resp = UserSerializer(user).data
        resp['_initial_password'] = new_password
        resp['credentials'] = {
            'username': user.username,
            'temp_password': new_password,
            'email_address': getattr(getattr(user, 'profile', None), 'email_address', None) or user.email or None,
            'phone_number': getattr(getattr(user, 'profile', None), 'phone_number', None),
        }
        resp['delivery'] = delivery
        resp['handover'] = {
            'token': token,
            'expires_minutes': 15,
            'print_credentials_url': f"/api/users/{user.id}/print-credentials/?token={token}",
        }
        return Response(resp)

    def update(self, request, *args, **kwargs):
        role = request.data.get('role', None)
        phone_number = request.data.get('phone_number', None)
        email_address = request.data.get('email_address', None)

        data = request.data.copy()
        # These belong to UserProfile, not auth.User.
        data.pop('role', None)
        data.pop('phone_number', None)
        data.pop('email_address', None)

        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)

        # Update profile (create if missing).
        defaults = {}
        if role is not None:
            defaults['role'] = role
        if phone_number is not None:
            defaults['phone_number'] = (str(phone_number).strip() or None)
        if email_address is not None:
            defaults['email_address'] = (str(email_address).strip().lower() or None)
        if defaults:
            defaults['avatar'] = (serializer.instance.first_name[:2] if serializer.instance.first_name else serializer.instance.username[:2]).upper()
            try:
                UserProfile.objects.update_or_create(user=serializer.instance, defaults=defaults)
            except IntegrityError as e:
                msg = str(e).lower()
                if 'userprofile.email_address' in msg:
                    return Response({'detail': 'Email address already in use.'}, status=status.HTTP_400_BAD_REQUEST)
                if 'userprofile.phone_number' in msg:
                    return Response({'detail': 'Phone number already in use.'}, status=status.HTTP_400_BAD_REQUEST)
                raise

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='USER_UPDATED',
            ip_address=get_client_ip(request),
            details=f'User {serializer.instance.username} updated by {request.user.username}.',
        )
        return Response(UserSerializer(serializer.instance).data)

    def partial_update(self, request, *args, **kwargs):
        kwargs['partial'] = True
        return self.update(request, *args, **kwargs)


class AuthViewSet(viewsets.ViewSet):
    permission_classes = [permissions.AllowAny]

    def _finalize_login(self, request, authenticated_user, ip_address, user_agent):
        """
        Common post-auth login flow:
        - Django login()
        - ensure profile exists + update last login IP/UA
        - upsert UserSession (unique session_key)
        - audit log
        """
        if not request.session.session_key:
            request.session.save()
        login(request, authenticated_user)
        # Ensure we have a stable session key after login() (Django may rotate keys).
        if not request.session.session_key:
            request.session.save()

        # Preserve existing role if present; don't overwrite teachers/parents into "admin".
        try:
            existing_profile = authenticated_user.profile
            role = existing_profile.role
        except UserProfile.DoesNotExist:
            # SECURITY: least-privilege fallback. Users created outside the staff
            # provisioning flows (e.g. social login) must never be auto-granted admin.
            role = 'superadmin' if authenticated_user.is_superuser else 'parent'

        UserProfile.objects.update_or_create(
            user=authenticated_user,
            defaults={
                'role': role,
                'avatar': (authenticated_user.first_name[:2] if authenticated_user.first_name else authenticated_user.username[:2]).upper(),
                'last_login_ip': ip_address,
                'last_login_ua': user_agent,
            }
        )
        # session_key is unique in our UserSession table; don't crash on repeated logins.
        UserSession.objects.update_or_create(
            session_key=request.session.session_key,
            defaults={
                'user': authenticated_user,
                'ip_address': ip_address,
                'user_agent': user_agent,
                'is_active': True,
                'logout_time': None,
                'login_time': timezone.now(),
            }
        )
        SecurityAuditLog.objects.create(
            user=authenticated_user,
            event_type='LOGIN_SUCCESS',
            ip_address=ip_address,
            details=f'User {authenticated_user.username} logged in successfully.',
        )
        return Response({'status': 'logged in', 'user': UserSerializer(authenticated_user).data})

    @action(detail=False, methods=['get'], authentication_classes=[], permission_classes=[permissions.AllowAny], url_path='csrf')
    @method_decorator(ensure_csrf_cookie)
    def csrf(self, request):
        """
        Returns a fresh CSRF token and ensures the CSRF cookie is set.
        Useful for SPA clients that may have a stale token/cookie pair.
        """
        return Response({'csrfToken': get_token(request)})

    # Explicitly protect sensitive unauthenticated endpoints as DRF viewsets are
    # CSRF-exempt by default unless the action is decorated.
    @action(detail=False, methods=['post'], authentication_classes=[])
    @method_decorator(csrf_protect)
    def login(self, request):
        identifier = request.data.get('identifier')
        password = request.data.get('password')
        # Type-check: arrays/objects used to crash downstream string handling (500).
        if not isinstance(identifier, str) or not isinstance(password, str):
            return Response({'detail': 'identifier and password must be strings.'}, status=status.HTTP_400_BAD_REQUEST)
        if not identifier or not password:
            return Response({'detail': 'identifier and password are required.'}, status=status.HTTP_400_BAD_REQUEST)
        ip_address = get_client_ip(request)
        user_agent = get_user_agent(request)

        # Basic brute-force rate limiting (per IP + identifier).
        # This is intentionally simple (cache-based) to work without Redis.
        # Production can swap to a stronger rate limiter.
        ident_key = re.sub(r'[^a-zA-Z0-9@.+_-]', '_', str(identifier))[:80]
        rl_key = f'login_rl:{ip_address}:{ident_key}'
        fails = int(cache.get(rl_key, 0) or 0)
        if fails >= 8:
            SecurityAuditLog.objects.create(
                user=None,
                event_type='LOGIN_RATE_LIMITED',
                ip_address=ip_address,
                details=f'Rate limit hit for identifier={identifier}.',
            )
            return Response({'detail': 'Too many failed attempts. Try again in 15 minutes.'}, status=status.HTTP_429_TOO_MANY_REQUESTS)

        user, user_profile = resolve_user_and_profile(identifier)
        
        if user:
            # Account lock (per user) after repeated failures.
            lock_key = f'login_lock:user:{user.id}'
            if cache.get(lock_key):
                SecurityAuditLog.objects.create(
                    user=user,
                    event_type='ACCOUNT_LOCKED',
                    ip_address=ip_address,
                    details=f'Login blocked: account is temporarily locked for {user.username}.',
                )
                return Response({'detail': 'Account temporarily locked due to repeated failed attempts. Try again later.'}, status=status.HTTP_423_LOCKED)

            authenticated_user = authenticate(username=user.username, password=password)
            if authenticated_user:
                cache.delete(rl_key)

                # New-device audit: compare previous IP/UA (best-effort).
                try:
                    prev = authenticated_user.profile
                    if (prev.last_login_ip and prev.last_login_ip != ip_address) or (prev.last_login_ua and prev.last_login_ua != user_agent):
                        SecurityAuditLog.objects.create(
                            user=authenticated_user,
                            event_type='NEW_DEVICE_LOGIN',
                            ip_address=ip_address,
                            details=f'New device/session detected for {authenticated_user.username}.',
                        )
                except Exception:
                    pass

                # Optional 2FA (OTP) enforcement when user enabled it.
                prof = user_profile or UserProfile.objects.filter(user=authenticated_user).first()
                user_role = (prof.role if prof else None) or ('superadmin' if authenticated_user.is_superuser else 'admin')
                twofa = bool(prof and prof.two_factor_enabled)
                if twofa and user_role not in ['student', 'parent']:
                    if not request.session.session_key:
                        request.session.save()
                    # Invalidate previous OTPs for login 2FA.
                    OTP.objects.filter(
                        user=authenticated_user,
                        purpose='login_2fa',
                        is_used=False,
                        expires_at__gt=timezone.now(),
                    ).update(is_used=True)
                    otp_code = generate_otp()
                    expires_at = timezone.now() + timedelta(minutes=10)
                    OTP.objects.create(user=authenticated_user, code=otp_code, purpose='login_2fa', expires_at=expires_at)

                    # Send OTP (email preferred, SMS fallback).
                    channels = []
                    to_email = (prof.email_address if prof else None) or (authenticated_user.email or None)
                    to_phone = (prof.phone_number if prof else None)
                    sent = False
                    if to_email:
                        try:
                            send_email(
                                subject='Login OTP - Bitende Junior School',
                                recipient_list=[to_email],
                                template_name='school/emails/otp_email.html',
                                context={'otp_code': otp_code, 'purpose': 'Login verification', 'expires_minutes': 10},
                            )
                            channels.append('email')
                            sent = True
                        except Exception:
                            pass
                    if (not sent) and to_phone:
                        try:
                            send_sms(to_phone, f"Your login OTP is {otp_code}. Expires in 10 minutes.")
                            channels.append('sms')
                            sent = True
                        except Exception:
                            pass
                    if not sent:
                        return Response({'detail': '2FA is enabled but no email/phone is configured. Contact admin.'}, status=status.HTTP_400_BAD_REQUEST)

                    request.session['pending_2fa_user_id'] = authenticated_user.id
                    request.session.save()
                    SecurityAuditLog.objects.create(
                        user=authenticated_user,
                        event_type='LOGIN_2FA_SENT',
                        ip_address=ip_address,
                        details=f'2FA OTP sent via {",".join(channels) or "unknown"} for {authenticated_user.username}.',
                    )
                    return Response({'status': 'otp_required', 'detail': 'OTP sent.', 'channels': channels, 'expires_minutes': 10})

                return self._finalize_login(request, authenticated_user, ip_address, user_agent)
            else:
                cache.set(rl_key, fails + 1, timeout=15 * 60)
                SecurityAuditLog.objects.create(user=user, event_type='LOGIN_FAILURE', ip_address=ip_address, details=f'Failed login attempt for user {user.username}.')
                # Per-user failures -> lock (30 mins) after 6 bad attempts (in addition to RL).
                user_fail_key = f'login_fail:user:{user.id}'
                uf = int(cache.get(user_fail_key, 0) or 0) + 1
                cache.set(user_fail_key, uf, timeout=30 * 60)
                if uf >= 6:
                    cache.set(lock_key, 1, timeout=30 * 60)
                    SecurityAuditLog.objects.create(
                        user=user,
                        event_type='ACCOUNT_LOCKED',
                        ip_address=ip_address,
                        details=f'Account locked for 30 minutes after {uf} failed attempts for {user.username}.',
                    )
        SecurityAuditLog.objects.create(user=None, event_type='LOGIN_FAILURE', ip_address=ip_address, details=f'Failed login attempt with identifier {identifier}.')
        return Response({'status': 'unauthorized', 'detail': 'Invalid credentials.'}, status=status.HTTP_401_UNAUTHORIZED)

    @action(detail=False, methods=['post'], url_path='confirm-2fa', permission_classes=[permissions.AllowAny])
    @method_decorator(csrf_protect)
    def confirm_2fa(self, request):
        """
        Confirm OTP for login when two_factor_enabled is set.
        Requires a pending user id stored in session by /auth/login/.
        """
        otp_code = (request.data.get('otp_code') or '').strip()
        ip_address = get_client_ip(request)
        user_agent = get_user_agent(request)
        if not otp_code:
            return Response({'detail': 'otp_code is required.'}, status=status.HTTP_400_BAD_REQUEST)

        uid = request.session.get('pending_2fa_user_id')
        if not uid:
            return Response({'detail': 'No pending 2FA login. Please login again.'}, status=status.HTTP_400_BAD_REQUEST)

        # Cap wrong attempts per pending login so codes cannot be brute-forced.
        attempts = int(request.session.get('pending_2fa_attempts', 0) or 0)
        if attempts >= 5:
            try:
                del request.session['pending_2fa_user_id']
                del request.session['pending_2fa_attempts']
            except Exception:
                pass
            SecurityAuditLog.objects.create(user=None, event_type='OTP_INVALID_OR_EXPIRED', ip_address=ip_address, details='2FA attempts exhausted; pending login cleared.')
            return Response({'detail': 'Too many wrong codes. Please sign in again to receive a new one.'}, status=status.HTTP_429_TOO_MANY_REQUESTS)

        user = User.objects.filter(id=uid).first()
        if not user:
            return Response({'detail': 'User not found.'}, status=status.HTTP_400_BAD_REQUEST)

        valid = OTP.objects.filter(
            user=user,
            code=otp_code,
            purpose='login_2fa',
            is_used=False,
            expires_at__gt=timezone.now(),
        ).first()
        if not valid:
            request.session['pending_2fa_attempts'] = attempts + 1
            remaining = 5 - (attempts + 1)
            SecurityAuditLog.objects.create(
                user=user,
                event_type='OTP_INVALID_OR_EXPIRED',
                ip_address=ip_address,
                details=f'Invalid/expired login OTP for {user.username}.',
            )
            detail = 'Invalid or expired OTP.'
            if remaining > 0:
                detail += f' {remaining} attempt(s) left.'
            return Response({'detail': detail}, status=status.HTTP_400_BAD_REQUEST)

        valid.is_used = True
        valid.save(update_fields=['is_used'])
        try:
            del request.session['pending_2fa_user_id']
            del request.session['pending_2fa_attempts']
        except Exception:
            pass

        return self._finalize_login(request, user, ip_address, user_agent)

    @action(detail=False, methods=['post'])
    def logout(self, request):
        if request.user.is_authenticated:
            user_session = UserSession.objects.filter(user=request.user, session_key=request.session.session_key, is_active=True).first()
            if user_session:
                user_session.logout_time = timezone.now()
                user_session.is_active = False
                user_session.save()
            SecurityAuditLog.objects.create(user=request.user, event_type='LOGOUT_SUCCESS', ip_address=get_client_ip(request), details=f'User {request.user.username} logged out.')
        logout(request)
        return Response({'status': 'logged out'})

    @action(detail=False, methods=['post'], url_path='request-password-reset', authentication_classes=[])
    @method_decorator(csrf_protect)
    def request_password_reset(self, request):
        identifier = request.data.get('identifier')
        if not identifier:
            return Response({'detail': 'identifier is required.'}, status=status.HTTP_400_BAD_REQUEST)
        ip_address = get_client_ip(request)
        generic_detail = 'If an account exists for that identifier, an OTP has been sent to the registered contact.'
        ident_key = re.sub(r'[^a-zA-Z0-9@.+_-]', '_', str(identifier))[:80]
        rl_key = f'pwreset_rl:{ip_address}:{ident_key}'
        attempts = int(cache.get(rl_key, 0) or 0)
        if attempts >= 5:
            return Response({'detail': generic_detail}, status=status.HTTP_200_OK)
        cache.set(rl_key, attempts + 1, timeout=15 * 60)

        user, user_profile = resolve_user_and_profile(identifier)
        if user_profile and user_profile.user:
            user = user_profile.user
            OTP.objects.filter(user=user, purpose='password_reset', is_used=False, expires_at__gt=timezone.now()).update(is_used=True)

            otp_code = generate_otp()
            expires_at = timezone.now() + timedelta(minutes=15)
            OTP.objects.create(user=user, code=otp_code, purpose='password_reset', expires_at=expires_at)
            SecurityAuditLog.objects.create(user=user, event_type='OTP_REQUEST', ip_address=ip_address, details=f'Password reset OTP requested for {identifier}.')

            sent = False
            if user_profile.email_address:
                try:
                    sent = bool(send_email(
                        subject='Password Reset OTP - Bitende Junior School',
                        recipient_list=[user_profile.email_address],
                        template_name='school/emails/otp_email.html',
                        context={'otp_code': otp_code, 'user_name': user.first_name or user.username}
                    ))
                except Exception:
                    sent = False
            if user_profile.phone_number:
                try:
                    sms_message = f'Your Bitende Junior School password reset code is {otp_code}. It expires in 15 minutes.'
                    sent = bool(send_sms(user_profile.phone_number, sms_message)) or sent
                except Exception:
                    pass
            if not sent:
                SecurityAuditLog.objects.create(
                    user=user,
                    event_type='OTP_REQUEST_FAILED',
                    ip_address=ip_address,
                    details=f'Password reset OTP could not be delivered for {identifier}.',
                )
        else:
            SecurityAuditLog.objects.create(user=None, event_type='OTP_REQUEST_FAILED', ip_address=ip_address, details=f'Password reset OTP requested for unknown identifier {identifier}.')
        return Response({'detail': generic_detail}, status=status.HTTP_200_OK)

    @action(detail=False, methods=['post'], url_path='confirm-password-reset', authentication_classes=[])
    @method_decorator(csrf_protect)
    def confirm_password_reset(self, request):
        identifier = request.data.get('identifier')
        otp_code = request.data.get('otp_code')
        new_password = request.data.get('new_password')
        if not identifier or not otp_code or not new_password:
            return Response({'detail': 'identifier, otp_code and new_password are required.'}, status=status.HTTP_400_BAD_REQUEST)

        ip_address = get_client_ip(request)
        ident_key = re.sub(r'[^a-zA-Z0-9@.+_-]', '_', str(identifier))[:80]
        rl_key = f'pwreset_confirm_rl:{ip_address}:{ident_key}'
        attempts = int(cache.get(rl_key, 0) or 0)
        if attempts >= 10:
            return Response(
                {'detail': 'Too many invalid OTP attempts. Request a new password-reset code and try again later.'},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        user, user_profile = resolve_user_and_profile(identifier)
        if not user_profile or not user_profile.user:
            return Response({'detail': 'Invalid identifier.'}, status=status.HTTP_404_NOT_FOUND)

        try:
            validate_password(str(new_password), user=user)
        except ValidationError as e:
            return Response({'detail': 'Password does not meet security requirements.', 'errors': list(e.messages)}, status=status.HTTP_400_BAD_REQUEST)

        valid_otp = OTP.objects.filter(user=user, code=otp_code, purpose='password_reset', is_used=False, expires_at__gt=timezone.now()).first()

        if valid_otp:
            user.set_password(new_password)
            user.save()
            valid_otp.is_used = True
            valid_otp.save()
            cache.delete(rl_key)
            SecurityAuditLog.objects.create(user=user, event_type='PASSWORD_RESET_SUCCESS', ip_address=ip_address, details=f'Password for {user.username} reset successfully.')
            return Response({'detail': 'Password reset successfully. You can now log in with your new password.'}, status=status.HTTP_200_OK)
        else:
            cache.set(rl_key, attempts + 1, timeout=15 * 60)
            SecurityAuditLog.objects.create(user=user, event_type='OTP_INVALID_OR_EXPIRED', ip_address=ip_address, details=f'Invalid or expired OTP provided for {user.username}.')
            return Response({'detail': 'Invalid or expired OTP.'}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['get', 'patch'])
    def me(self, request):
        if not request.user.is_authenticated:
            return Response({'status': 'not authenticated'}, status=status.HTTP_401_UNAUTHORIZED)

        if request.method.lower() == 'get':
            return Response(UserSerializer(request.user).data)

        # PATCH: Update basic profile fields for the currently authenticated user.
        data = request.data or {}
        u = request.user
        for f in ['first_name', 'last_name', 'email']:
            if f in data:
                setattr(u, f, (data.get(f) or '').strip())
        u.save()

        try:
            p = u.profile
        except Exception:
            # SECURITY: least-privilege fallback; see _finalize_login.
            p = UserProfile.objects.create(user=u, role='parent', avatar=(u.username[:2]).upper())

        if 'phone_number' in data:
            p.phone_number = (data.get('phone_number') or '').strip() or None
        if 'email_address' in data:
            p.email_address = (data.get('email_address') or '').strip() or None
        if 'profile_data' in data and isinstance(data.get('profile_data'), dict):
            # Only allow a small set of keys to avoid junk / sensitive data writes from clients.
            allowed = {'address', 'bio', 'job_title', 'theme'}
            incoming = {k: (data.get('profile_data') or {}).get(k) for k in allowed if k in (data.get('profile_data') or {})}
            existing = p.profile_data if isinstance(p.profile_data, dict) else {}
            p.profile_data = {**(existing or {}), **incoming}
        if 'two_factor_enabled' in data:
            want = bool(data.get('two_factor_enabled'))
            if want:
                # Require at least one delivery channel to be configured.
                has_email = bool((p.email_address or '').strip() or (u.email or '').strip())
                has_phone = bool((p.phone_number or '').strip())
                if not (has_email or has_phone):
                    return Response({'detail': 'Add an email address or phone number before enabling 2FA.'}, status=status.HTTP_400_BAD_REQUEST)
            p.two_factor_enabled = want
        if 'notification_prefs' in data and isinstance(data.get('notification_prefs'), dict):
            # Only allow known keys to avoid junk in DB.
            allowed = {'in_app', 'finance', 'academic', 'events', 'security', 'system'}
            incoming = {k: bool(v) for k, v in (data.get('notification_prefs') or {}).items() if k in allowed}
            existing = p.notification_prefs if isinstance(p.notification_prefs, dict) else {}
            p.notification_prefs = {**(existing or {}), **incoming}
        if 'photo_url' in data:
            v = (data.get('photo_url') or '').strip()
            p.photo_url = v or None
        p.avatar = (u.first_name[:2] if u.first_name else u.username[:2]).upper()
        p.save()

        SecurityAuditLog.objects.create(
            user=u,
            event_type='PROFILE_UPDATED',
            ip_address=get_client_ip(request),
            details='User updated their profile details.',
        )
        return Response(UserSerializer(u).data)

    @action(detail=False, methods=['get'], url_path='sessions', permission_classes=[permissions.IsAuthenticated])
    def sessions(self, request):
        sessions = UserSession.objects.filter(user=request.user).order_by('-login_time')[:20]
        logs = SecurityAuditLog.objects.filter(user=request.user).order_by('-timestamp')[:20]
        return Response({
            'sessions': UserSessionSerializer(sessions, many=True).data,
            'security_logs': SecurityAuditLogSerializer(logs, many=True).data,
        })

    @action(detail=False, methods=['post'], url_path='logout-other-sessions', permission_classes=[permissions.IsAuthenticated])
    def logout_other_sessions(self, request):
        current_key = request.session.session_key
        qs = UserSession.objects.filter(user=request.user, is_active=True).exclude(session_key=current_key)
        n = qs.update(is_active=False, logout_time=timezone.now())
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='LOGOUT_OTHER_SESSIONS',
            ip_address=get_client_ip(request),
            details=f'Logged out {n} other sessions.',
        )
        return Response({'detail': f'Logged out {n} other sessions.'})

    @action(detail=False, methods=['post'], url_path='change-password', permission_classes=[permissions.IsAuthenticated])
    def change_password(self, request):
        current_password = request.data.get('current_password')
        new_password = request.data.get('new_password')

        if not current_password or not new_password:
            return Response({'detail': 'current_password and new_password are required.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            validate_password(str(new_password), user=request.user)
        except ValidationError as e:
            return Response({'detail': 'Password does not meet security requirements.', 'errors': list(e.messages)}, status=status.HTTP_400_BAD_REQUEST)

        if not request.user.check_password(current_password):
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='PASSWORD_CHANGE_FAILED',
                ip_address=get_client_ip(request),
                details='Incorrect current password provided.',
            )
            return Response({'detail': 'Incorrect current password.'}, status=status.HTTP_400_BAD_REQUEST)

        request.user.set_password(new_password)
        request.user.save()
        # Clear must-change flag after a successful password update.
        try:
            p = request.user.profile
            if p.must_change_password:
                p.must_change_password = False
                p.save(update_fields=['must_change_password'])
        except Exception:
            pass
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='PASSWORD_CHANGED',
            ip_address=get_client_ip(request),
            details=f'Password changed by {request.user.username}.',
        )
        return Response({'detail': 'Password changed successfully.'}, status=status.HTTP_200_OK)

