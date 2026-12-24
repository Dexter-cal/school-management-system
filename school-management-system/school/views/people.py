"""Bitende SMS viewsets: people (split from the former monolithic views.py)."""
from .common import *  # noqa: F401,F403  (helpers, constants, permission classes)
from .common import (  # explicit imports for names used below
    ADMIN_ROLE_LIST,
    IsPayrollUser,
    IsStaffAdmin,
    IsStaffAdminOrTeacherReadOnly,
    IsSuperUser,
    SimpleFilterMixin,
    _apply_uploaded_media_to_field,
    _build_student_finance_timeline,
    _clean_optional_email,
    _current_term,
    _get_handover_payload,
    _issue_handover_token,
    _recommended_username,
    _record_fee_reminder_log,
    _refresh_finance_commitments,
    _send_parent_portal_bundle,
    _send_staff_portal_bundle,
    _unique_username,
    can_manage_passwords,
    get_client_ip,
    get_role,
    get_student_scope,
    get_system_setting,
    get_teacher_scope,
    is_admin_role,
    logger,
    notify_roles,
    notify_user,
)

__all__ = ['ClassSubjectViewSet', 'OtherStaffViewSet', 'SchoolClassViewSet', 'StudentGuardianLinkViewSet', 'StudentViewSet', 'SubjectViewSet', 'TeacherViewSet']


class SchoolClassViewSet(viewsets.ModelViewSet):
    queryset = SchoolClass.objects.all()
    serializer_class = SchoolClassSerializer

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [permissions.IsAuthenticated()]
        role = get_role(self.request.user)
        if role == 'superadmin' or is_admin_role(role):
            return [permissions.IsAuthenticated()]
        return [permissions.IsAdminUser()]

    def destroy(self, request, *args, **kwargs):
        if not IsSuperUser().has_permission(request, self):
            return Response({'detail': 'Only super admin can delete classes.'}, status=status.HTTP_403_FORBIDDEN)
        return super().destroy(request, *args, **kwargs)


class TeacherViewSet(viewsets.ModelViewSet):
    queryset = Teacher.objects.all()
    serializer_class = TeacherSerializer

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [permissions.IsAuthenticated()]
        role = get_role(self.request.user)
        if role == 'superadmin' or is_admin_role(role):
            return [permissions.IsAuthenticated()]
        return [permissions.IsAdminUser()]

    def get_queryset(self):
        qs = super().get_queryset()
        role = get_role(self.request.user)
        if role in ('parent', 'student'):
            # SECURITY: the full staff directory (personal phones/emails/usernames)
            # must not be enumerable by portal users. The class-teacher contact a
            # parent needs is already exposed via StudentSerializer.class_teacher.
            return qs.none()
        return qs

    def destroy(self, request, *args, **kwargs):
        if not IsSuperUser().has_permission(request, self):
            return Response({'detail': 'Only super admin can delete teachers.'}, status=status.HTTP_403_FORBIDDEN)
        return super().destroy(request, *args, **kwargs)

    def create(self, request, *args, **kwargs):
        first_name = request.data.get('first_name')
        last_name = request.data.get('last_name')
        phone = request.data.get('phone')
        email = request.data.get('email')
        subjects = request.data.get('subjects', [])
        assigned_class = request.data.get('assigned_class', None)
        employment_type = request.data.get('employment_type', 'Permanent')
        password_mode = (request.data.get('password_mode') or 'auto').strip().lower()
        manual_password = request.data.get('password')

        email = (str(email).strip() if email is not None else '')
        email = email or None

        # Email can be optional (SMS + print handover still works).
        if not all([first_name, last_name, phone]):
            return Response({'detail': 'Missing required teacher details.'}, status=status.HTTP_400_BAD_REQUEST)

        if password_mode not in ['auto', 'manual']:
            return Response({'detail': 'password_mode must be auto or manual.'}, status=status.HTTP_400_BAD_REQUEST)

        # Duplicate phone/email used to surface as an IntegrityError 500; give a clear 400.
        if UserProfile.objects.filter(phone_number=phone).exists() or Teacher.objects.filter(phone=phone).exists():
            return Response({'detail': 'A staff member or user with this phone number already exists.'}, status=status.HTTP_400_BAD_REQUEST)
        if email and (UserProfile.objects.filter(email_address=email).exists() or Teacher.objects.filter(email=email).exists()):
            return Response({'detail': 'A staff member or user with this email already exists.'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            # Generate Employee ID (row-locked to avoid duplicate IDs under concurrency)
            id_counter, created = IDCounter.objects.select_for_update().get_or_create(entity_type='teacher', defaults={'current_count': 0})
            id_counter.current_count += 1
            id_counter.save()
            employee_id = f"T{id_counter.current_count:03d}" # T001, T002, etc.

            # Generate a readable username and keep it unique.
            username = _unique_username(
                _recommended_username(first_name=first_name, last_name=last_name, role='teacher'),
                fallback='teacher',
            )

            # Generate or accept a temporary password (never stored in plain text; only returned once).
            if password_mode == 'manual':
                if not manual_password:
                    return Response({'detail': 'Manual password is required.'}, status=status.HTTP_400_BAD_REQUEST)
                try:
                    validate_password(str(manual_password))
                except ValidationError as e:
                    return Response({'detail': 'Password does not meet security requirements.', 'errors': list(e.messages)}, status=status.HTTP_400_BAD_REQUEST)
                temporary_password = str(manual_password)
            else:
                temporary_password = generate_random_password(12)

            # Create Django User
            user = User.objects.create_user(username=username, password=temporary_password, first_name=first_name, last_name=last_name, email=(email or ''))
            
            # Create UserProfile
            UserProfile.objects.create(
                user=user,
                role='teacher',
                avatar=(first_name[:2]).upper(),
                phone_number=phone,
                email_address=email,
                must_change_password=True,
            )

            # Create Teacher profile
            teacher_instance = Teacher.objects.create(
                user=user,
                first_name=first_name,
                last_name=last_name,
                phone=phone,
                email=email,
                subjects=subjects,
                assigned_class=assigned_class or '',
                employment_type=employment_type,
                employee_id=employee_id
            )

            # Send credentials (Email/SMS) and issue a short-lived print token for handover.
            login_url = request.build_absolute_uri('/') # Adjust as needed for your frontend login page
            _, delivery = _send_staff_portal_bundle(
                request,
                display_name=f'{first_name} {last_name}'.strip() or username,
                role_label='Teacher',
                username=username,
                password=temporary_password,
                email=email,
                phone=phone,
                subject='Your Bitende Junior School login details',
                mode_label='Teacher account setup',
            )
            if delivery['email_sent']:
                SecurityAuditLog.objects.create(user=request.user, event_type='CREDENTIALS_EMAIL_SENT', ip_address=get_client_ip(request), details=f'Teacher credentials email sent to {email} for {username}.')
            elif delivery['email_attempted']:
                SecurityAuditLog.objects.create(user=request.user, event_type='CREDENTIALS_EMAIL_FAILED', ip_address=get_client_ip(request), details=f'Failed to send teacher credentials email to {email} for {username}.')
            if delivery['sms_sent']:
                SecurityAuditLog.objects.create(user=request.user, event_type='CREDENTIALS_SMS_SENT', ip_address=get_client_ip(request), details=f'Teacher credentials SMS sent to {phone} for {username}.')
            elif delivery['sms_attempted']:
                SecurityAuditLog.objects.create(user=request.user, event_type='CREDENTIALS_SMS_FAILED', ip_address=get_client_ip(request), details=f'Failed to send teacher credentials SMS to {phone} for {username}.')

            token = _issue_handover_token('teacher', teacher_instance.id, { 
                'username': username, 
                'password': temporary_password, 
                'login_url': login_url, 
            }) 
 
            # Persistent print queue item for Reception (auto-wiped after printing or expiry). 
            try: 
                PrintQueueItem.objects.create( 
                    kind='teacher_credentials', 
                    status='queued', 
                    title=f"Teacher credentials: {first_name} {last_name}".strip(), 
                    teacher=teacher_instance, 
                    payload={'username': username, 'password': temporary_password, 'login_url': login_url}, 
                    is_sensitive=True, 
                    expires_at=timezone.now() + timedelta(hours=24), 
                    requested_by=request.user, 
                ) 
            except Exception as e: 
                SecurityAuditLog.objects.create( 
                    user=request.user, 
                    event_type='PRINTQ_ENQUEUE_FAILED', 
                    ip_address=get_client_ip(request), 
                    details=f'Failed to enqueue teacher credentials for teacher_id={teacher_instance.id}: {e}', 
                ) 

            SecurityAuditLog.objects.create(user=request.user, event_type='TEACHER_REGISTERED', ip_address=get_client_ip(request), details=f'Teacher {first_name} {last_name} ({employee_id}) registered by {request.user.username}.')
            try:
                notify_roles(
                    list(dict.fromkeys(['superadmin', 'reception'] + ADMIN_ROLE_LIST)),
                    category='system',
                    title='Teacher registered',
                    message=f'{first_name} {last_name} was added as a teacher account.',
                    link_page='teachers',
                    link_object_id=teacher_instance.id,
                    meta={'teacher_id': teacher_instance.id, 'username': username, 'employee_id': employee_id},
                    event_key=f'teacher_registered:{teacher_instance.id}',
                )
                notify_user(
                    user,
                    category='system',
                    title='Your teacher account is ready',
                    message='Your portal account has been created. Use the issued credentials to sign in and change your password on first login.',
                    link_page='dashboard',
                    link_object_id=teacher_instance.id,
                    meta={'username': username, 'employee_id': employee_id},
                    force=True,
                    event_key=f'teacher_account_ready:{teacher_instance.id}',
                )
            except Exception:
                pass
            data = dict(TeacherSerializer(teacher_instance).data)
            data['credentials'] = {
                'username': username,
                'temp_password': temporary_password,
                'email_address': email,
                'phone_number': phone,
            }
            data['delivery'] = delivery
            data['handover'] = {
                'token': token,
                'expires_minutes': 15,
                'print_teacher_credentials_url': f"/api/teachers/{teacher_instance.id}/print-credentials/?token={token}",
            }
            return Response(data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'], url_path='print-appointment-letter')
    def print_appointment_letter(self, request, pk=None):
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or role in ['reception']):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        teacher = self.get_object()
        token = request.query_params.get('token')
        payload = _get_handover_payload('teacher', teacher.id, token)
        if not payload:
            return Response({'detail': 'Handover token missing or expired. Re-generate credentials to print.'}, status=status.HTTP_400_BAD_REQUEST)
        base_salary = TeacherSalary.objects.filter(teacher=teacher).values_list('base_salary', flat=True).first()
        pdf_buffer = generate_teacher_appointment_letter_pdf(
            teacher,
            payload.get('username'),
            payload.get('password'),
            payload.get('login_url'),
            base_salary=base_salary,
            employment_type=teacher.employment_type,
        )
        fn = f"teacher_appointment_letter_${teacher.employee_id or teacher.id}.pdf".replace('$', '')
        return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf')

    @action(detail=True, methods=['get'], url_path='print-credentials') 
    def print_credentials(self, request, pk=None): 
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or role in ['reception']):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        teacher = self.get_object()
        token = request.query_params.get('token')
        payload = _get_handover_payload('teacher', teacher.id, token)
        if not payload:
            return Response({'detail': 'Handover token missing or expired. Re-generate credentials to print.'}, status=status.HTTP_400_BAD_REQUEST)
        pdf_buffer = generate_teacher_credential_pdf(teacher, payload.get('username'), payload.get('password'), payload.get('login_url')) 
        fn = f"teacher_credentials_{teacher.employee_id or teacher.id}.pdf" 
        return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf') 
 
    @action(detail=True, methods=['post'], url_path='assign-class-teacher') 
    def assign_class_teacher(self, request, pk=None): 
        """ 
        Promote a teacher to be Class Teacher for a class/section. DOS/Superadmin only. 
        """ 
        role = get_role(request.user) 
        if not (role == 'superadmin' or role == 'dos' or request.user.is_superuser): 
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN) 
 
        teacher = self.get_object() 
        class_id = (request.data or {}).get('class_id') 
        section = ((request.data or {}).get('section') or '').strip().upper() or None 
        if not str(class_id).isdigit(): 
            return Response({'detail': 'class_id is required.'}, status=status.HTTP_400_BAD_REQUEST) 
        school_class = SchoolClass.objects.filter(id=int(class_id)).first() 
        if not school_class: 
            return Response({'detail': 'Class not found.'}, status=status.HTTP_404_NOT_FOUND) 
 
        with transaction.atomic(): 
            # Ensure only one active class teacher per class/section. 
            Teacher.objects.filter( 
                class_teacher_class=school_class, 
                class_teacher_section=section, 
                is_class_teacher=True, 
            ).exclude(id=teacher.id).update(is_class_teacher=False, class_teacher_class=None, class_teacher_section=None) 
 
            teacher.class_teacher_class = school_class 
            teacher.class_teacher_section = section 
            teacher.is_class_teacher = True 
            teacher.save(update_fields=['class_teacher_class', 'class_teacher_section', 'is_class_teacher']) 
 
            # Keep the legacy SchoolClass.teacher_a string in sync (best-effort). 
            try: 
                school_class.teacher_a = f"{teacher.first_name} {teacher.last_name}".strip() 
                school_class.save(update_fields=['teacher_a']) 
            except Exception: 
                pass 
 
        SecurityAuditLog.objects.create( 
            user=request.user, 
            event_type='CLASS_TEACHER_ASSIGNED', 
            ip_address=get_client_ip(request), 
            details=f'Assigned teacher_id={teacher.id} as class teacher for class_id={school_class.id} section={(section or "(none)")}.', 
        ) 
        return Response(TeacherSerializer(teacher).data) 
 
    @action(detail=True, methods=['post'], url_path='unassign-class-teacher') 
    def unassign_class_teacher(self, request, pk=None): 
        role = get_role(request.user) 
        if not (role == 'superadmin' or role == 'dos' or request.user.is_superuser): 
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN) 
        teacher = self.get_object() 
        teacher.is_class_teacher = False 
        teacher.class_teacher_class = None 
        teacher.class_teacher_section = None 
        teacher.save(update_fields=['is_class_teacher', 'class_teacher_class', 'class_teacher_section']) 
        SecurityAuditLog.objects.create( 
            user=request.user, 
            event_type='CLASS_TEACHER_UNASSIGNED', 
            ip_address=get_client_ip(request), 
            details=f'Unassigned teacher_id={teacher.id} from class teacher.', 
        ) 
        return Response(TeacherSerializer(teacher).data) 
 
    @action(detail=False, methods=['get'], url_path='class-teacher/overview') 
    def class_teacher_overview(self, request): 
        """Teacher-only: overview for the class teacher's assigned class.""" 
        if get_role(request.user) != 'teacher': 
            return Response({'detail': 'Only teachers can access this.'}, status=status.HTTP_403_FORBIDDEN) 
        try: 
            t = request.user.teacher_profile 
        except Exception: 
            return Response({'detail': 'Teacher profile not found.'}, status=status.HTTP_404_NOT_FOUND) 
        if not getattr(t, 'is_class_teacher', False) or not getattr(t, 'class_teacher_class_id', None): 
            return Response({'detail': 'You are not assigned as a class teacher.'}, status=status.HTTP_403_FORBIDDEN) 
 
        school_class = t.class_teacher_class 
        section = (t.class_teacher_section or '').strip().upper() 
 
        active_term = _current_term() 
        if not active_term: 
            return Response({'detail': 'No active term.'}, status=status.HTTP_400_BAD_REQUEST) 
 
        qs = Student.objects.filter(current_class=school_class, status__in=['active', 'repeating']) 
        if section: 
            qs = qs.filter(section__iexact=section) 
        students = list(qs.order_by('first_name', 'last_name')) 
        ids = [s.id for s in students] 
 
        marks = Mark.objects.filter(student_id__in=ids, term=active_term.term_number, year=active_term.academic_year) 
        avgs = marks.values('student_id').annotate(avg_score=Avg('score')) 
        avg_map = {a['student_id']: float(a['avg_score'] or 0) for a in avgs} 
        class_avg = float(sum(avg_map.values()) / max(1, len(avg_map))) if avg_map else 0.0 
 
        # Attendance trend (last 7 days). 
        trend = [] 
        today = timezone.localdate() 
        for i in range(6, -1, -1): 
            d = today - timedelta(days=i) 
            day_qs = Attendance.objects.filter(student_id__in=ids, date=d) 
            present = day_qs.filter(status__iexact='Present').count() 
            total = day_qs.count() 
            trend.append({ 
                'date': d.isoformat(), 
                'present': int(present), 
                'marked': int(total), 
            }) 
 
        # Top/bottom performers. 
        ranked = sorted([ 
            { 
                'student_id': s.id, 
                'student_name': f"{s.first_name} {s.last_name}".strip(), 
                'avg': float(avg_map.get(s.id, 0.0)), 
            } for s in students 
        ], key=lambda x: x['avg'], reverse=True) 
 
        return Response({ 
            'class': { 
                'id': school_class.id, 
                'level': school_class.level, 
                'section': section, 
            }, 
            'term': { 
                'academic_year': active_term.academic_year, 
                'term_number': active_term.term_number, 
                'start_date': str(active_term.start_date), 
                'end_date': str(active_term.end_date), 
            }, 
            'stats': { 
                'students': len(students), 
                'class_average': class_avg, 
            }, 
            'attendance_trend': trend, 
            'top_students': ranked[:5], 
            'bottom_students': list(reversed(ranked[-5:])) if len(ranked) >= 5 else sorted(ranked, key=lambda x: x['avg'])[:5], 
        }) 

    def update(self, request, *args, **kwargs):
        """
        Keep the linked Django User/UserProfile in sync when teacher details change.
        """
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)

        teacher = serializer.instance
        if teacher.user:
            u = teacher.user
            u.first_name = teacher.first_name
            u.last_name = teacher.last_name
            if teacher.email:
                u.email = teacher.email
            u.save()
            try:
                p = u.profile
                p.phone_number = teacher.phone
                p.email_address = teacher.email
                p.avatar = (teacher.first_name[:2] if teacher.first_name else u.username[:2]).upper()
                p.save()
            except Exception:
                pass

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='TEACHER_UPDATED',
            ip_address=get_client_ip(request),
            details=f'Teacher {teacher.employee_id} updated by {request.user.username}.',
        )
        return Response(serializer.data)

    def partial_update(self, request, *args, **kwargs):
        kwargs['partial'] = True
        return self.update(request, *args, **kwargs)


class StudentViewSet(viewsets.ModelViewSet):
    queryset = Student.objects.select_related('current_class', 'previous_class').all().order_by('current_class__level', 'section', 'student_id')
    serializer_class = StudentSerializer

    def _can_edit_student_profiles(self, user) -> bool:
        role = get_role(user)
        return bool(user and user.is_authenticated and (role == 'superadmin' or is_admin_role(role)))

    def get_permissions(self):
        return [permissions.IsAuthenticated()]

    def destroy(self, request, *args, **kwargs):
        if not IsSuperUser().has_permission(request, self):
            return Response({'detail': 'Only super admin can delete students.'}, status=status.HTTP_403_FORBIDDEN)
        student = self.get_object()
        # The delete confirmation promises the student's portal login is removed.
        # Deactivate (never delete) the auto-created account so a deleted student
        # cannot leave an active orphaned login behind.
        try:
            portal_user = User.objects.filter(username=student.student_id).first()
            if portal_user and portal_user.is_active:
                portal_user.is_active = False
                portal_user.save(update_fields=['is_active'])
        except Exception:
            pass
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=['get'], url_path='print-registration-form')
    def print_registration_form(self, request, pk=None):
        student = self.get_object()
        pdf_buffer = generate_student_registration_pdf(student)
        fn = f"registration_form_${student.student_id}.pdf".replace('$', '')
        return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf')

    @action(detail=True, methods=['get'], url_path='print-admission-letter')
    def print_admission_letter(self, request, pk=None):
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or role in ['reception']):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        student = self.get_object()
        token = request.query_params.get('token')
        payload = _get_handover_payload('student', student.id, token)
        if not payload:
            return Response({'detail': 'Handover token missing or expired. Re-generate credentials to print.'}, status=status.HTTP_400_BAD_REQUEST)
        tmpl = None
        try:
            v = SystemSetting.objects.filter(key='admission_letter_template').values_list('value', flat=True).first()
            if isinstance(v, dict):
                tmpl = v.get('text') or None
            elif isinstance(v, str):
                tmpl = v or None
        except Exception:
            tmpl = None
        pdf_buffer = generate_admission_letter_pdf(
            student,
            payload.get('login_url') or request.build_absolute_uri('/'),
            parent_username=payload.get('parent_username'),
            parent_password=payload.get('parent_password'),
            student_username=payload.get('student_username'),
            student_password=payload.get('student_password'),
            template_text=tmpl,
        )
        fn = f"admission_letter_{student.student_id}.pdf"
        return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf')

    @action(detail=True, methods=['get'], url_path='print-credentials', permission_classes=[permissions.IsAuthenticated])
    def print_credentials(self, request, pk=None):
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or role in ['reception']):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        student = self.get_object()
        token = request.query_params.get('token')
        payload = _get_handover_payload('student', student.id, token)
        if not payload:
            return Response({'detail': 'Handover token missing or expired. Re-generate credentials to print.'}, status=status.HTTP_400_BAD_REQUEST)
        login_url = payload.get('login_url') or request.build_absolute_uri('/')
        if not (payload.get('parent_username') or payload.get('student_username')):
            return Response({'detail': 'No credentials available in handover token.'}, status=status.HTTP_400_BAD_REQUEST)

        pdf_buffer = generate_family_credential_pdf(
            parent_name=student.parent_name or 'Parent/Guardian',
            student_name=f"{student.first_name} {student.last_name}",
            student_id=student.student_id,
            login_url=login_url,
            parent_phone=payload.get('parent_username') or student.parent_phone,
            parent_email=payload.get('parent_email'),
            parent_password=payload.get('parent_password'),
            student_username=payload.get('student_username'),
            student_password=payload.get('student_password'),
        )
        fn = f"family_credentials_{student.student_id}.pdf"
        return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf')

    def get_queryset(self):
        qs = super().get_queryset()
        role = get_role(self.request.user)

        # Unknown or missing roles must never fall through to the unrestricted
        # student list. Known admin, bursar, and reception roles need the full
        # list for their school duties; parent, teacher, and student are scoped
        # below to their own linked records/classes.
        if role not in {'superadmin', 'bursar', 'reception', 'teacher', 'parent', 'student'} and not is_admin_role(role):
            return qs.none()

        if role == 'parent':
            phone = getattr(getattr(self.request.user, 'profile', None), 'phone_number', None)
            linked_ids = list(StudentGuardianLink.objects.filter(parent_user=self.request.user, is_active=True).values_list('student_id', flat=True))
            if not phone and not linked_ids:
                return qs.none()
            q = Q(id__in=linked_ids)
            if phone:
                q = q | Q(parent_phone=phone) | Q(parent_phone2=phone)
            return qs.filter(q)

        if role == 'teacher':
            lvl, sec = get_teacher_scope(self.request.user)
            if not lvl or not sec:
                return qs.none()
            return qs.filter(current_class__level=lvl, section=sec)

        if role == 'student':
            stu, _, _ = get_student_scope(self.request.user)
            if not stu:
                return qs.none()
            qs = qs.filter(id=stu.id)

        q = (self.request.query_params.get('q') or '').strip()
        class_id = (self.request.query_params.get('class_id') or '').strip()
        class_level = (self.request.query_params.get('class_level') or '').strip()
        section = (self.request.query_params.get('section') or '').strip()
        status_v = (self.request.query_params.get('status') or '').strip()

        if q:
            qs = qs.filter(
                Q(student_id__icontains=q)
                | Q(first_name__icontains=q)
                | Q(last_name__icontains=q)
                | Q(parent_name__icontains=q)
                | Q(parent_phone__icontains=q)
                | Q(parent_phone2__icontains=q)
            )
        if class_id.isdigit():
            qs = qs.filter(current_class_id=int(class_id))
        if class_level:
            qs = qs.filter(current_class__level__iexact=class_level)
        if section:
            qs = qs.filter(section__iexact=section)
        if status_v:
            qs = qs.filter(status__iexact=status_v)
        return qs

    @action(detail=False, methods=['get'], url_path='parent-candidates')
    def parent_candidates(self, request):
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or role == 'reception'):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        q = (request.query_params.get('q') or '').strip()
        if len(q) < 2:
            return Response([])
        profiles = (
            UserProfile.objects.select_related('user')
            .filter(role='parent')
            .filter(
                Q(user__first_name__icontains=q)
                | Q(user__last_name__icontains=q)
                | Q(phone_number__icontains=q)
                | Q(email_address__icontains=q)
                | Q(user__username__icontains=q)
            )
            .order_by('user__first_name', 'user__last_name')[:15]
        )
        rows = []
        for p in profiles:
            user = p.user
            linked = list(
                StudentGuardianLink.objects.filter(parent_user=user, is_active=True)
                .select_related('student')
                .values_list('student__student_id', flat=True)[:8]
            )
            rows.append({
                'id': p.id,
                'user_id': user.id,
                'username': user.username,
                'name': f"{user.first_name} {user.last_name}".strip(),
                'phone_number': p.phone_number,
                'email_address': p.email_address or user.email,
                'linked_students': linked,
            })
        return Response(rows)

    @action(detail=False, methods=['get'], url_path='mine')
    def mine(self, request):
        role = get_role(request.user)
        if role == 'student':
            # Students see exactly their own record (own marks/attendance/fees
            # endpoints already scope the same way).
            stu, _, _ = get_student_scope(request.user)
            if not stu:
                return Response([])
            serializer = self.get_serializer([stu], many=True)
            return Response(serializer.data)
        if role != 'parent':
            return Response({'detail': 'Only parent users can access this.'}, status=status.HTTP_403_FORBIDDEN)
        serializer = self.get_serializer(self.get_queryset(), many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'], url_path='history')
    def history(self, request, pk=None):
        """
        Student "full history" for dashboards:
        - payments
        - marks
        - attendance
        Access is constrained by get_queryset()/permissions.
        """
        student = self.get_object()

        # Results hold: parents/students can be blocked from seeing marks/report data for a term due to fees.
        role = get_role(request.user)
        if role in ['parent', 'student']:
            active_term = _current_term()
            if active_term:
                inv = Invoice.objects.filter(student=student, academic_year=active_term.academic_year, term_number=active_term.term_number).first()
                if inv and getattr(inv, 'results_blocked', False):
                    # Still return payments/attendance so parent can see balances and make payment.
                    payments = Payment.objects.filter(student=student).order_by('-received_at')[:60]
                    attendance = Attendance.objects.filter(student=student).order_by('-date')[:90]
                    return Response({
                        'student': StudentSerializer(student).data,
                        'payments': PaymentSerializer(payments, many=True).data,
                        'marks': [],
                        'attendance': AttendanceSerializer(attendance, many=True).data,
                        'results_blocked': True,
                        'results_block_reason': inv.results_block_reason or 'Results are temporarily unavailable.',
                        'term': {'academic_year': active_term.academic_year, 'term_number': active_term.term_number},
                    }, status=status.HTTP_200_OK)

        payments = Payment.objects.filter(student=student).order_by('-received_at')[:60]
        marks = Mark.objects.filter(student=student).order_by('-year', '-term', 'subject')[:200]
        attendance = Attendance.objects.filter(student=student).order_by('-date')[:90]
        return Response({
            'student': StudentSerializer(student).data,
            'payments': PaymentSerializer(payments, many=True).data,
            'marks': MarkSerializer(marks, many=True).data,
            'attendance': AttendanceSerializer(attendance, many=True).data,
        })

    @action(detail=True, methods=['get'], url_path='finance-timeline')
    def finance_timeline(self, request, pk=None):
        student = self.get_object()
        pairs = InstallmentPlan.objects.filter(student=student).values_list('academic_year', 'term_number').distinct()
        for year_v, term_v in pairs:
            _refresh_finance_commitments(student, year_v, term_v)

        plans = InstallmentPlan.objects.filter(student=student).prefetch_related('items').order_by('-created_at')[:40]
        promises = FeePromise.objects.filter(student=student).select_related('installment').order_by('-created_at')[:80]
        reminders = FeeReminderLog.objects.filter(student=student).order_by('-created_at')[:120]
        invoices = Invoice.objects.filter(student=student).order_by('-academic_year', '-term_number')[:20]

        return Response({
            'student': StudentSerializer(student).data,
            'plans': InstallmentPlanSerializer(plans, many=True).data,
            'promises': FeePromiseSerializer(promises, many=True).data,
            'reminders': FeeReminderLogSerializer(reminders, many=True).data,
            'invoices': InvoiceSerializer(invoices, many=True).data,
            'timeline': _build_student_finance_timeline(student),
        })

    def create(self, request, *args, **kwargs):
        if not self._can_edit_student_profiles(request.user):
            return Response({'detail': 'Only administrators can create or edit student profiles.'}, status=status.HTTP_403_FORBIDDEN)
        parent_name = str(request.data.get('parent_name') or '').strip()
        parent_relationship = str(request.data.get('parent_relationship') or '').strip()
        parent_phone = str(request.data.get('parent_phone') or '').strip() or None
        existing_parent_user_id = str(request.data.get('existing_parent_user') or '').strip()
        # Fail fast with a 400 instead of a raw 500 from User.objects.create_user
        # when required pieces are missing.
        first_name_v = str((request.data.get('first_name') or '')).strip()
        last_name_v = str((request.data.get('last_name') or '')).strip()
        if not first_name_v or not last_name_v:
            return Response({'detail': 'first_name and last_name are required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not existing_parent_user_id and not parent_phone:
            return Response({'detail': 'parent_phone is required for a new parent account (or pass existing_parent_user to reuse one).'}, status=status.HTTP_400_BAD_REQUEST)
        # auth_user.first_name / Student.parent_name / parent_relationship are NOT NULL;
        # default them instead of crashing mid-transaction.
        if not parent_name:
            parent_name = f"{first_name_v} {last_name_v} Guardian".strip()
        if not parent_relationship:
            parent_relationship = 'Guardian'
        try:
            parent_email = _clean_optional_email(request.data.get('parent_email'))
        except ValidationError:
            return Response({'detail': 'Enter a valid parent email address.'}, status=status.HTTP_400_BAD_REQUEST)
        parent_password_mode = (request.data.get('parent_password_mode') or 'auto').strip().lower()
        parent_manual_password = request.data.get('parent_password')
        student_password_mode = (request.data.get('student_password_mode') or 'auto').strip().lower()
        student_manual_password = request.data.get('student_password')
        photo_url = request.data.get('photo_url')
        student_data = request.data.copy()
        # `parent_email` is used for creating/updating the parent portal profile, but Student has no such field.
        student_data.pop('parent_email', None)
        student_data.pop('parent_password_mode', None)
        student_data.pop('parent_password', None)
        student_data.pop('student_password_mode', None)
        student_data.pop('student_password', None)
        student_data.pop('existing_parent_user', None)
        student_data.pop('photo_url', None)

        if parent_password_mode not in ['auto', 'manual']:
            return Response({'detail': 'parent_password_mode must be auto or manual.'}, status=status.HTTP_400_BAD_REQUEST)
        if student_password_mode not in ['auto', 'manual']:
            return Response({'detail': 'student_password_mode must be auto or manual.'}, status=status.HTTP_400_BAD_REQUEST)
        if parent_email:
            email_owner = UserProfile.objects.filter(email_address__iexact=parent_email).exclude(phone_number=parent_phone).first()
            if email_owner:
                return Response({'detail': 'That parent email is already linked to another portal account.'}, status=status.HTTP_400_BAD_REQUEST)

        # Validate the uploaded photo path BEFORE opening the transaction: an
        # early-return 400 inside `atomic()` would COMMIT the whole
        # student/parent bundle while the client sees an error (and retries
        # would then collide with the parent phone/username).
        if photo_url is not None:
            try:
                if not default_storage.exists(str(photo_url)):
                    return Response({'detail': 'Uploaded photo file could not be found. Re-upload the photo.'}, status=status.HTTP_400_BAD_REQUEST)
            except Exception:
                return Response({'detail': 'Uploaded photo could not be validated. Re-upload the photo.'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            # Generate Student ID (BJS-YYYY-XXXX)
            current_year = date.today().year
            id_counter, created = IDCounter.objects.select_for_update().get_or_create(entity_type='student', defaults={'current_count': 0})
            id_counter.current_count += 1
            id_counter.save()
            student_id = f"BJS-{current_year}-{id_counter.current_count:04d}"
            student_data['student_id'] = student_id

            # Create/Get Parent User and UserProfile
            parent_username = parent_phone
            temporary_password = None
            parent_user_profile = None
            if existing_parent_user_id.isdigit():
                parent_user_profile = UserProfile.objects.filter(id=int(existing_parent_user_id), role='parent').first()
                if not parent_user_profile:
                    return Response({'detail': 'Selected parent account was not found.'}, status=status.HTTP_400_BAD_REQUEST)
                parent_user = parent_user_profile.user
                parent_phone = parent_phone or parent_user_profile.phone_number or parent_user.username
                parent_username = parent_user.username
                if not parent_email:
                    parent_email = parent_user_profile.email_address or parent_user.email
            elif parent_phone:
                parent_user_profile = UserProfile.objects.filter(phone_number=parent_phone).first()

            if not parent_user_profile:
                parent_user = User.objects.filter(username=parent_username).first()
                if not parent_user:
                    if parent_password_mode == 'manual':
                        if not parent_manual_password:
                            return Response({'detail': 'Manual parent password is required.'}, status=status.HTTP_400_BAD_REQUEST)
                        try:
                            validate_password(str(parent_manual_password))
                        except ValidationError as e:
                            return Response({'detail': 'Parent password does not meet security requirements.', 'errors': list(e.messages)}, status=status.HTTP_400_BAD_REQUEST)
                        temporary_password = str(parent_manual_password)
                    else:
                        temporary_password = generate_random_password(12)
                    parent_user = User.objects.create_user(
                        username=parent_username,
                        password=temporary_password,
                        first_name=parent_name,
                        email=parent_email or '',
                    )

                if parent_email and parent_user.email != parent_email:
                    parent_user.email = parent_email
                    parent_user.save(update_fields=['email'])

                parent_user_profile = UserProfile.objects.create(
                    user=parent_user,
                    role='parent',
                    avatar=(parent_name[:2]).upper(),
                    phone_number=parent_phone,
                    email_address=parent_email,
                    must_change_password=True,
                )
                SecurityAuditLog.objects.create(user=parent_user, event_type='PARENT_ACCOUNT_CREATED', ip_address=get_client_ip(request), details=f'Parent account {parent_username} created during student registration.')
            else:
                parent_user = parent_user_profile.user
                # If parent user exists, ensure profile is updated with new student's parent info if needed
                update_fields = []
                if parent_email and parent_user_profile.email_address != parent_email:
                    parent_user_profile.email_address = parent_email
                    update_fields.append('email_address')
                if parent_phone and parent_user_profile.phone_number != parent_phone:
                    parent_user_profile.phone_number = parent_phone
                    update_fields.append('phone_number')
                if update_fields:
                    parent_user_profile.save(update_fields=update_fields)
                if parent_email and parent_user.email != parent_email:
                    parent_user.email = parent_email
                    parent_user.save(update_fields=['email'])
                # temporary_password remains None if account already exists
            # Create Student instance
            serializer = self.get_serializer(data=student_data)
            serializer.is_valid(raise_exception=True)
            student_instance = serializer.save(student_id=student_id)
            if photo_url is not None:
                try:
                    _apply_uploaded_media_to_field(student_instance, 'photo', photo_url)
                except ValidationError as e:
                    return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

            # Always create an explicit guardian link for the parent account to this student.
            # This makes "one parent account, many children" work even if phone numbers change later.
            try:
                StudentGuardianLink.objects.get_or_create(
                    parent_user=parent_user,
                    student=student_instance,
                    defaults={'relationship': (parent_relationship or 'parent'), 'is_active': True, 'created_by': request.user},
                )
            except Exception:
                pass

            # Deliver parent credentials if new parent account and no email (PDF handover).
            # If email exists, we send a combined parent+student credential message later (after student account is ensured).
            if temporary_password and not parent_email:
                login_url = request.build_absolute_uri('/') # Adjust as needed
                pdf_buffer = generate_parent_credential_pdf(
                    parent_name=parent_name,
                    student_name=f'{student_instance.first_name} {student_instance.last_name}',
                    student_id=student_instance.student_id,
                    login_url=login_url,
                    phone_number=parent_phone,
                    password=temporary_password
                )
                # In a real application, you might save this PDF or return it as a download.
                # For now, we'll just log that it was generated.
                logger.info(f"Parent credential PDF generated for {parent_name} (student: {student_instance.first_name} {student_instance.last_name})")

            # Create/Get Student portal account (username = student_id)
            student_username = student_instance.student_id
            student_temp_password = None
            student_user = User.objects.filter(username=student_username).first()
            if not student_user:
                if student_password_mode == 'manual':
                    if not student_manual_password:
                        return Response({'detail': 'Manual student password is required.'}, status=status.HTTP_400_BAD_REQUEST)
                    try:
                        validate_password(str(student_manual_password))
                    except ValidationError as e:
                        return Response({'detail': 'Student password does not meet security requirements.', 'errors': list(e.messages)}, status=status.HTTP_400_BAD_REQUEST)
                    student_temp_password = str(student_manual_password)
                else:
                    student_temp_password = generate_random_password(12)
                student_user = User.objects.create_user(
                    username=student_username,
                    password=student_temp_password,
                    first_name=student_instance.first_name,
                    last_name=student_instance.last_name,
                )
                UserProfile.objects.create(
                    user=student_user,
                    role='student',
                    avatar=((student_instance.first_name[:1] + student_instance.last_name[:1]).upper() if student_instance.first_name and student_instance.last_name else student_username[:2].upper()),
                    must_change_password=True,
                )
                SecurityAuditLog.objects.create(
                    user=student_user,
                    event_type='STUDENT_ACCOUNT_CREATED',
                    ip_address=get_client_ip(request),
                    details=f'Student portal account created for {student_instance.student_id}.',
                )

            login_url = request.build_absolute_uri('/')
            _, delivery = _send_parent_portal_bundle(
                request,
                student_instance,
                parent_email=parent_email,
                parent_password=temporary_password,
                student_username=student_username,
                student_password=student_temp_password,
                subject='Bitende Junior School registration confirmation and portal access',
                mode_label='Registration confirmation',
            )
            if delivery['email_sent']:
                SecurityAuditLog.objects.create(
                    user=request.user,
                    event_type='CREDENTIALS_EMAIL_SENT',
                    ip_address=get_client_ip(request),
                    details=f'Credentials email sent to {parent_email} for {student_instance.student_id}.',
                )
            elif parent_email and bool(get_system_setting('send_credentials_email', True)):
                SecurityAuditLog.objects.create(
                    user=request.user,
                    event_type='CREDENTIALS_EMAIL_FAILED',
                    ip_address=get_client_ip(request),
                    details=f'Failed to send credentials email to {parent_email} for {student_instance.student_id}.',
                )
            if delivery['sms_sent']:
                SecurityAuditLog.objects.create(
                    user=request.user,
                    event_type='CREDENTIALS_SMS_SENT',
                    ip_address=get_client_ip(request),
                    details=f'Credentials SMS sent to {student_instance.parent_phone} for {student_instance.student_id}.',
                )
            elif student_instance.parent_phone and bool(get_system_setting('send_credentials_sms', True)):
                SecurityAuditLog.objects.create(
                    user=request.user,
                    event_type='CREDENTIALS_SMS_FAILED',
                    ip_address=get_client_ip(request),
                    details=f'Failed to send credentials SMS to {student_instance.parent_phone} for {student_instance.student_id}.',
                )
            
            SecurityAuditLog.objects.create(user=request.user, event_type='STUDENT_REGISTERED', ip_address=get_client_ip(request), details=f'Student {student_instance.first_name} {student_instance.last_name} ({student_instance.student_id}) registered by {request.user.username}.')
            try:
                notify_roles(
                    list(dict.fromkeys(['superadmin', 'reception', 'bursar'] + ADMIN_ROLE_LIST)),
                    category='system',
                    title='Student registered',
                    message=f'{student_instance.first_name} {student_instance.last_name} joined {getattr(getattr(student_instance, "current_class", None), "level", "school")} {student_instance.section}.',
                    link_page='students',
                    link_object_id=student_instance.id,
                    student=student_instance,
                    school_class=getattr(student_instance, 'current_class', None),
                    meta={'student_id': student_instance.id, 'student_system_id': student_instance.student_id},
                    event_key=f'student_registered:{student_instance.id}',
                )
                notify_user(
                    parent_user,
                    category='system',
                    title='Student registration complete',
                    message=f'{student_instance.first_name} {student_instance.last_name} has been linked to your parent portal.',
                    link_page='profile',
                    link_object_id=student_instance.id,
                    student=student_instance,
                    school_class=getattr(student_instance, 'current_class', None),
                    meta={'student_system_id': student_instance.student_id},
                    force=True,
                    event_key=f'parent_student_registered:{student_instance.id}:{parent_user.id}',
                )
                notify_user(
                    student_user,
                    category='system',
                    title='Your student portal is ready',
                    message='Your school portal account has been created. Sign in using the issued credentials and change your password after first login.',
                    link_page='dashboard',
                    link_object_id=student_instance.id,
                    student=student_instance,
                    school_class=getattr(student_instance, 'current_class', None),
                    meta={'student_system_id': student_instance.student_id},
                    force=True,
                    event_key=f'student_portal_ready:{student_instance.id}',
                )
            except Exception:
                pass
            headers = self.get_success_headers(serializer.data)
            data = dict(serializer.data)
            # One-time display for admin/reception to hand over credentials if email isn't used.
            data['credentials'] = {
                'parent_username': parent_username,
                'parent_email': parent_email,
                'parent_temp_password': temporary_password,
                'student_username': student_username,
                'student_temp_password': student_temp_password,
            }
            # Short-lived token to allow printing admission letter / credential sheets with passwords.
            token = _issue_handover_token('student', student_instance.id, { 
                'login_url': login_url, 
                'parent_username': parent_username, 
                'parent_email': parent_email,
                'parent_password': temporary_password, 
                'student_username': student_username, 
                'student_password': student_temp_password, 
            }) 
            data['handover'] = { 
                'token': token, 
                'expires_minutes': 15, 
                'print_admission_letter_url': f"/api/students/{student_instance.id}/print-admission-letter/?token={token}", 
                'print_credentials_url': f"/api/students/{student_instance.id}/print-credentials/?token={token}", 
            } 
 
            # Persistent print queue items for Reception (auto-wiped after printing or expiry). 
            try: 
                expires_at = timezone.now() + timedelta(hours=24) 
                base_payload = { 
                    'login_url': login_url, 
                    'parent_username': parent_username, 
                    'parent_email': parent_email,
                    'parent_password': temporary_password, 
                    'student_username': student_username, 
                    'student_password': student_temp_password, 
                } 
                PrintQueueItem.objects.create( 
                    kind='admission_letter', 
                    status='queued', 
                    title=f"Admission letter: {student_instance.first_name} {student_instance.last_name}".strip(), 
                    student=student_instance, 
                    payload=base_payload, 
                    is_sensitive=True, 
                    expires_at=expires_at, 
                    requested_by=request.user, 
                ) 
                PrintQueueItem.objects.create( 
                    kind='parent_credentials', 
                    status='queued', 
                    title=f"Parent credentials: {student_instance.first_name} {student_instance.last_name}".strip(), 
                    student=student_instance, 
                    payload=base_payload, 
                    is_sensitive=True, 
                    expires_at=expires_at, 
                    requested_by=request.user, 
                ) 
                PrintQueueItem.objects.create( 
                    kind='student_credentials', 
                    status='queued', 
                    title=f"Student credentials: {student_instance.first_name} {student_instance.last_name}".strip(), 
                    student=student_instance, 
                    payload=base_payload, 
                    is_sensitive=True, 
                    expires_at=expires_at, 
                    requested_by=request.user, 
                ) 
            except Exception as e: 
                SecurityAuditLog.objects.create( 
                    user=request.user, 
                    event_type='PRINTQ_ENQUEUE_FAILED', 
                    ip_address=get_client_ip(request), 
                    details=f'Failed to enqueue student prints for student_id={student_instance.id}: {e}', 
                ) 
            data['delivery'] = delivery
            return Response(data, status=status.HTTP_201_CREATED, headers=headers) 

    @action(detail=True, methods=['post'], url_path='reset-portals')
    def reset_portals(self, request, pk=None):
        """
        Resets parent and/or student portal passwords and returns new temporary credentials.
        Only superadmin, headteacher, or DOS can do this.
        """
        if not can_manage_passwords(request.user):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        student = self.get_object()
        reset_parent = bool(request.data.get('reset_parent', True))
        reset_student = bool(request.data.get('reset_student', True))

        parent_username = student.parent_phone
        parent_user = None
        try:
            parent_profile = UserProfile.objects.filter(phone_number=student.parent_phone, role='parent').first()
            parent_user = parent_profile.user if parent_profile else User.objects.filter(username=parent_username).first()
        except Exception:
            parent_user = User.objects.filter(username=parent_username).first()

        student_username = student.student_id
        student_user = User.objects.filter(username=student_username).first()

        out = {
            'parent_username': parent_username,
            'parent_email': None,
            'student_username': student_username,
            'parent_temp_password': None,
            'student_temp_password': None,
        }

        with transaction.atomic():
            if reset_parent and parent_user:
                pw = generate_random_password()
                parent_user.set_password(pw)
                parent_user.save()
                out['parent_temp_password'] = pw
                try:
                    pp = parent_user.profile
                    pp.must_change_password = True
                    pp.save(update_fields=['must_change_password'])
                except Exception:
                    pass
                SecurityAuditLog.objects.create(user=request.user, event_type='PARENT_PASSWORD_RESET', ip_address=get_client_ip(request), details=f'Parent password reset for {parent_username}.')

            if reset_student:
                if not student_user:
                    pw = generate_random_password()
                    student_user = User.objects.create_user(username=student_username, password=pw, first_name=student.first_name, last_name=student.last_name)
                    UserProfile.objects.create(user=student_user, role='student', avatar=((student.first_name[:1] + student.last_name[:1]).upper() if student.first_name and student.last_name else student_username[:2].upper()))
                    out['student_temp_password'] = pw
                    SecurityAuditLog.objects.create(user=request.user, event_type='STUDENT_ACCOUNT_CREATED', ip_address=get_client_ip(request), details=f'Student account created during reset for {student_username}.')
                else:
                    pw = generate_random_password()
                    student_user.set_password(pw)
                    student_user.save()
                    out['student_temp_password'] = pw
                    try:
                        sp = student_user.profile
                        sp.must_change_password = True
                        sp.save(update_fields=['must_change_password'])
                    except Exception:
                        pass
                    SecurityAuditLog.objects.create(user=request.user, event_type='STUDENT_PASSWORD_RESET', ip_address=get_client_ip(request), details=f'Student password reset for {student_username}.')

        # Optional email to parent if available.
        parent_email = None
        try:
            pp = UserProfile.objects.filter(phone_number=student.parent_phone, role='parent').first()
            parent_email = pp.email_address if pp else None
        except Exception:
            parent_email = None
        out['parent_email'] = parent_email

        _, delivery = _send_parent_portal_bundle(
            request,
            student,
            parent_email=parent_email,
            parent_password=out['parent_temp_password'],
            student_username=out['student_username'],
            student_password=out['student_temp_password'],
            subject='Bitende Junior School portal password reset',
            mode_label='Password reset',
        )
        out['delivery'] = delivery
        if delivery['email_sent']:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='CREDENTIALS_EMAIL_SENT',
                ip_address=get_client_ip(request),
                details=f'Password reset email sent to {parent_email} for {student.student_id}.',
            )
        elif parent_email and bool(get_system_setting('send_credentials_email', True)):
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='CREDENTIALS_EMAIL_FAILED',
                ip_address=get_client_ip(request),
                details=f'Failed to send reset email to {parent_email} for {student.student_id}.',
            )
        if delivery['sms_sent']:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='CREDENTIALS_SMS_SENT',
                ip_address=get_client_ip(request),
                details=f'Password reset SMS sent to {student.parent_phone} for {student.student_id}.',
            )
        elif student.parent_phone and bool(get_system_setting('send_credentials_sms', True)):
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='CREDENTIALS_SMS_FAILED',
                ip_address=get_client_ip(request),
                details=f'Failed to send reset SMS to {student.parent_phone} for {student.student_id}.',
            )
 
        # Persistent print queue items for Reception (only when a temp password was generated). 
        try: 
            if out.get('parent_temp_password') or out.get('student_temp_password'): 
                login_url = request.build_absolute_uri('/') 
                payload = { 
                    'login_url': login_url, 
                    'parent_username': out.get('parent_username'), 
                    'parent_email': parent_email,
                    'parent_password': out.get('parent_temp_password'), 
                    'student_username': out.get('student_username'), 
                    'student_password': out.get('student_temp_password'), 
                } 
                expires_at = timezone.now() + timedelta(hours=24) 
                ids = [] 
                ids.append(PrintQueueItem.objects.create( 
                    kind='parent_credentials', 
                    status='queued', 
                    title=f"Parent credentials reset: {student.first_name} {student.last_name}".strip(), 
                    student=student, 
                    payload=payload, 
                    is_sensitive=True, 
                    expires_at=expires_at, 
                    requested_by=request.user, 
                ).id) 
                ids.append(PrintQueueItem.objects.create( 
                    kind='student_credentials', 
                    status='queued', 
                    title=f"Student credentials reset: {student.first_name} {student.last_name}".strip(), 
                    student=student, 
                    payload=payload, 
                    is_sensitive=True, 
                    expires_at=expires_at, 
                    requested_by=request.user, 
                ).id) 
                out['print_queue_ids'] = ids 
        except Exception as e: 
            SecurityAuditLog.objects.create( 
                user=request.user, 
                event_type='PRINTQ_ENQUEUE_FAILED', 
                ip_address=get_client_ip(request), 
                details=f'Failed to enqueue reset credentials prints for student_id={student.id}: {e}', 
            ) 
 
        return Response(out, status=status.HTTP_200_OK) 

    @action(detail=True, methods=['post'], url_path='send-fee-reminder')
    def send_fee_reminder(self, request, pk=None):
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or role in ['bursar', 'reception']):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        student = self.get_object()
        term_number = request.data.get('term_number')
        academic_year = request.data.get('academic_year')
        if not term_number or not academic_year:
            return Response({'detail': 'term_number and academic_year are required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            term_number = int(term_number)
            academic_year = int(academic_year)
        except Exception:
            return Response({'detail': 'Invalid term_number/academic_year.'}, status=status.HTTP_400_BAD_REQUEST)

        inv = Invoice.objects.filter(student=student, term_number=term_number, academic_year=academic_year).first()
        if not inv:
            return Response({'detail': 'No invoice found for that term/year.'}, status=status.HTTP_404_NOT_FOUND)

        balance = (inv.amount_due or 0) - (inv.amount_paid or 0)
        if balance < 0:
            balance = 0
        msg = (
            f"Bitende Junior School: Fees reminder for {student.first_name} {student.last_name} "
            f"({student.student_id}) Term {term_number} {academic_year}. "
            f"Due: UGX {inv.amount_due}. Paid: UGX {inv.amount_paid}. Balance: UGX {balance}. "
            f"Please clear the balance. Thank you."
        )
        if not student.parent_phone:
            return Response({'detail': 'Student has no parent phone number.'}, status=status.HTTP_400_BAD_REQUEST)

        if not bool(get_system_setting('send_fee_reminder_sms', True)):
            return Response({'detail': 'Fee reminder SMS is disabled by system settings.'}, status=status.HTTP_400_BAD_REQUEST)

        sms_ok = send_sms(student.parent_phone, msg)
        _record_fee_reminder_log(
            student=student,
            created_by=request.user,
            channel='sms',
            status_v='sent' if sms_ok else 'failed',
            recipient=student.parent_phone,
            message=msg,
            invoice=inv,
            provider='system_sms',
        )
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='FEE_REMINDER_SENT',
            ip_address=get_client_ip(request),
            details=f'SMS fee reminder sent to {student.parent_phone} for {student.student_id} T{term_number}/{academic_year}.',
        )
        return Response({'detail': 'Reminder sent.'}, status=status.HTTP_200_OK)

    def _ensure_parent_portal(self, parent_name, parent_phone, parent_email, request):
        if not parent_phone:
            return None
        parent_username = parent_phone
        parent_user_profile = UserProfile.objects.filter(phone_number=parent_phone).first()
        if not parent_user_profile:
            parent_user = User.objects.filter(username=parent_username).first()
            if not parent_user:
                # Create a parent account if it doesn't exist yet.
                temporary_password = generate_random_password()
                parent_user = User.objects.create_user(username=parent_username, password=temporary_password, first_name=parent_name or parent_username)
                SecurityAuditLog.objects.create(user=parent_user, event_type='PARENT_ACCOUNT_CREATED', ip_address=get_client_ip(request), details=f'Parent account {parent_username} created during student update.')
            UserProfile.objects.create(
                user=parent_user,
                role='parent',
                avatar=((parent_name or parent_username)[:2]).upper(),
                phone_number=parent_phone,
                email_address=parent_email,
            )
            return parent_user
        else:
            if parent_email:
                parent_user_profile.email_address = parent_email
                parent_user_profile.save()
            return parent_user_profile.user

    def update(self, request, *args, **kwargs):
        if not self._can_edit_student_profiles(request.user):
            return Response({'detail': 'Only administrators can create or edit student profiles.'}, status=status.HTTP_403_FORBIDDEN)
        parent_email = request.data.get('parent_email')
        photo_url = request.data.get('photo_url')
        data = request.data.copy()
        data.pop('parent_email', None)
        data.pop('photo_url', None)

        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        if photo_url is not None:
            try:
                _apply_uploaded_media_to_field(serializer.instance, 'photo', photo_url)
            except ValidationError as e:
                return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        parent_user = self._ensure_parent_portal(
            parent_name=serializer.instance.parent_name,
            parent_phone=serializer.instance.parent_phone,
            parent_email=parent_email,
            request=request,
        )
        if parent_user:
            try:
                StudentGuardianLink.objects.update_or_create(
                    parent_user=parent_user,
                    student=serializer.instance,
                    defaults={
                        'relationship': (serializer.instance.parent_relationship or 'parent'),
                        'is_active': True,
                        'created_by': request.user,
                    },
                )
            except Exception:
                pass

        # Keep student portal user names in sync (username == student_id).
        try:
            student_user = User.objects.filter(username=serializer.instance.student_id).first()
            if student_user:
                student_user.first_name = serializer.instance.first_name
                student_user.last_name = serializer.instance.last_name
                student_user.save()
        except Exception:
            pass
        return Response(serializer.data)

    def partial_update(self, request, *args, **kwargs):
        kwargs['partial'] = True
        return self.update(request, *args, **kwargs)


class SubjectViewSet(viewsets.ModelViewSet):
    queryset = Subject.objects.all().order_by('name')
    serializer_class = SubjectSerializer
    permission_classes = [permissions.IsAuthenticated, IsStaffAdminOrTeacherReadOnly]


class ClassSubjectViewSet(viewsets.ModelViewSet):
    queryset = ClassSubject.objects.select_related('school_class', 'subject').all().order_by('school_class__level', 'subject__name')
    serializer_class = ClassSubjectSerializer
    permission_classes = [permissions.IsAuthenticated, IsStaffAdminOrTeacherReadOnly]

    def get_queryset(self):
        qs = super().get_queryset()
        class_id = (self.request.query_params.get('school_class') or '').strip()
        if class_id.isdigit():
            qs = qs.filter(school_class_id=int(class_id))
        return qs


class StudentGuardianLinkViewSet(viewsets.ModelViewSet):
    queryset = StudentGuardianLink.objects.select_related('parent_user', 'student', 'created_by').all().order_by('-created_at')
    serializer_class = StudentGuardianLinkSerializer
    permission_classes = [IsStaffAdmin]

    def get_queryset(self):
        qs = super().get_queryset()
        parent = (self.request.query_params.get('parent_user') or '').strip()
        student = (self.request.query_params.get('student') or '').strip()
        active = (self.request.query_params.get('active') or '').strip()
        if parent.isdigit():
            qs = qs.filter(parent_user_id=int(parent))
        if student.isdigit():
            qs = qs.filter(student_id=int(student))
        if active in ['0', '1']:
            qs = qs.filter(is_active=(active == '1'))
        return qs

    def perform_create(self, serializer):
        parent_user = serializer.validated_data.get('parent_user')
        if not parent_user:
            raise ValidationError('parent_user is required.')
        role = get_role(parent_user)
        if role != 'parent':
            raise ValidationError('parent_user must have role=parent.')

        obj = serializer.save(created_by=self.request.user)
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='GUARDIAN_LINK_CREATED',
            ip_address=get_client_ip(self.request),
            details=f'Linked parent_user_id={obj.parent_user_id} to student_id={obj.student_id} rel={obj.relationship}.',
        )

    def perform_update(self, serializer):
        obj = serializer.save()
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='GUARDIAN_LINK_UPDATED',
            ip_address=get_client_ip(self.request),
            details=f'Guardian link updated id={obj.id} active={obj.is_active}.',
        )


class OtherStaffViewSet(SimpleFilterMixin, viewsets.ModelViewSet):
    queryset = OtherStaff.objects.filter(is_active=True)
    serializer_class = OtherStaffSerializer
    permission_classes = [permissions.IsAuthenticated, IsPayrollUser]
    simple_filters = ['role', 'is_active']
    search_fields = ['first_name', 'last_name', 'role']
    ordering_fields = ['first_name', 'last_name', 'base_salary', 'start_date']
    ordering = ['first_name', 'last_name']

