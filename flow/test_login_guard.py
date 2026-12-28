from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from .login_guard import LIMITS, MESSAGE
from .models import AuditLog, LoginThrottle

HOME, OUT = {'REMOTE_ADDR': '10.0.0.5'}, {'HTTP_CF_CONNECTING_IP': '200.1.1.1', 'REMOTE_ADDR': '172.18.0.2'}


class LoginGuardTests(TestCase):
    def setUp(self):
        get_user_model().objects.create_superuser('chefe', password='senha-certa-123')

    def enter(self, password='errada', name='chefe', url='/login/', **meta):
        return self.client.post(url, {'username': name, 'password': password}, **meta)

    def test_blocks_even_the_right_password_and_expires(self):
        for _ in range(LIMITS['pair']):
            response = self.enter(**OUT)
        self.assertContains(response, MESSAGE)
        self.assertContains(self.enter('senha-certa-123', **OUT), MESSAGE)
        self.assertContains(self.enter('senha-certa-123', name=' CHEFE ', **OUT), MESSAGE)
        self.assertContains(self.enter('senha-certa-123', url='/admin/login/', **OUT), MESSAGE)
        self.assertEqual(AuditLog.objects.get(action='login_blocked').object_id, '200.1.1.1')
        self.assertFalse(LoginThrottle.objects.filter(key__contains='chefe').exists())
        self.assertEqual(self.enter('senha-certa-123', **HOME).status_code, 302)
        LoginThrottle.objects.update(blocked_until=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.enter('senha-certa-123', **OUT).status_code, 302)

    def test_admin_login_counts_too(self):
        for _ in range(LIMITS['pair']):
            self.enter(url='/admin/login/', **OUT)
        self.assertContains(self.enter('senha-certa-123', **OUT), MESSAGE)

    def test_success_clears_the_counter(self):
        for _ in range(3):
            for _ in range(LIMITS['pair'] - 1):
                self.enter(**HOME)
            self.assertEqual(self.enter('senha-certa-123', **HOME).status_code, 302)

    def test_many_names_from_one_address(self):
        for number in range(LIMITS['address']):
            self.enter(name=f'nome{number}', **OUT)
        self.assertContains(self.enter('senha-certa-123', **OUT), MESSAGE)

    def test_distributed_attack_does_not_lock_the_internal_network(self):
        for number in range(LIMITS['user']):
            self.enter(HTTP_CF_CONNECTING_IP=f'200.2.0.{number}')
        self.assertContains(self.enter('senha-certa-123', HTTP_CF_CONNECTING_IP='200.3.0.1'), MESSAGE)
        self.assertEqual(self.enter('senha-certa-123', **HOME).status_code, 302)

    def test_visitor_cannot_choose_the_address(self):
        for number in range(LIMITS['pair']):
            self.enter(HTTP_X_FORWARDED_FOR=f'10.9.9.{number}, 200.4.0.1')
        self.assertContains(self.enter(HTTP_X_FORWARDED_FOR='10.9.9.99, 200.4.0.1'), MESSAGE)
