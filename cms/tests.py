from rest_framework.test import APITestCase

from cms.models import FileUpload, InfoBanner, MessageTemplate
from tests.test_utils import PermissionTestMixin, get_app_fixtures


class TestPosts(APITestCase, PermissionTestMixin):
    '''cms/post'''

    URL_PREFIX = '/api/cms/post'

    fixtures = get_app_fixtures([
        'base',
        'personal',
        'user'
    ]) + ['posts.json', 'post_links.json']

    post_expected_keys = [
        'id',
        'links',
        'caption',
        'short_text',
        'details',
        'added_at',
        'visible_after',
        'visible_until'
    ]

    def setUp(self):
        self.create_users()

    def test_get_status_code(self):
        '''status code 403'''
        self.check_permissions(self.URL_PREFIX + '/',
                               'GET', self.ONLY_STAFF_OK_RESPONSES, {})

    def test_get_specific_post(self):
        '''/0 content ok'''
        self.check_permissions(self.URL_PREFIX + '/visible',
                               'GET', self.PUBLIC_OK_RESPONSES, {})
        response = self.client.get(self.URL_PREFIX + '/visible', {}, 'json')
        self.assertEqual(response.status_code, 200)
        for key in self.post_expected_keys:
            self.assertIn(key, response.json()[0])

    def test_get_response_format(self):
        '''/visible returned object has good expected keys'''
        response_json = self.client.get(
            self.URL_PREFIX + '/visible', {}, 'json').json()
        self.assertTrue(len(response_json) > 0)
        for response in response_json:
            for key in self.post_expected_keys:
                self.assertIn(key, response)


class TestMenuItems(APITestCase, PermissionTestMixin):
    '''cms/menu-item'''

    URL_PREFIX = '/api/cms/menu-item'

    fixtures = get_app_fixtures([
        'base',
        'personal',
        'user'
    ]) + ['menu_items.json']

    def setUp(self):
        self.create_users()

    def test_get_status_code(self):
        '''check if any'''
        response = self.client.get(self.URL_PREFIX, {}, 'json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(len(response.json()) > 0)
        self.check_permissions(self.URL_PREFIX + '/',
                               'GET', self.PUBLIC_OK_RESPONSES, {})

    def test_get_status_code_specific_site(self):
        '''/1 check if any'''
        response = self.client.get(self.URL_PREFIX + '/on-site/1', {}, 'json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(len(response.json()) > 0)
        self.check_permissions(self.URL_PREFIX + '/on-site/1',
                               'GET', self.PUBLIC_OK_RESPONSES, {})


class TestInfoBannerPermissions(APITestCase, PermissionTestMixin):
    '''cms/info-banner'''

    URL_PREFIX = '/api/cms/info-banner'

    fixtures = get_app_fixtures(['base', 'competition', 'personal', 'user']) + [
        'flatpages.json', 'message_templates.json', 'info_banner.json']

    def setUp(self):
        self.create_users()

    def test_public_reads(self):
        '''banners the site shows logged out stay readable'''
        for path in ['/', '/competition/0/']:
            self.check_permissions(self.URL_PREFIX + path, 'GET',
                                   self.PUBLIC_OK_RESPONSES)

    def test_create_denied_for_non_staff(self):
        '''non-staff cannot create a banner; staff gets past the permission check'''
        body = {'message': 'Nový banner'}
        self.check_permissions(self.URL_PREFIX + '/', 'POST',
                               {'competitor': 403, None: 403}, body)
        self.assertFalse(
            InfoBanner.objects.filter(message='Nový banner').exists())
        # The serializer exposes only the rendered message, so banners are
        # created in Django admin and a staff POST ends in validation.
        self.check_permissions(self.URL_PREFIX + '/', 'POST',
                               {'strom': 400}, body)


class TestMessageTemplatePermissions(APITestCase, PermissionTestMixin):
    '''cms/message-template'''

    URL_PREFIX = '/api/cms/message-template'

    fixtures = get_app_fixtures(['base', 'personal', 'user']) + [
        'message_templates.json']

    def setUp(self):
        self.create_users()

    def test_list_only_staff(self):
        '''templates are an admin tool'''
        self.check_permissions(self.URL_PREFIX + '/', 'GET',
                               self.ONLY_STAFF_OK_RESPONSES)

    def test_update_only_staff(self):
        '''non-staff cannot edit a template, staff can'''
        url = self.URL_PREFIX + '/0/'
        self.check_permissions(url, 'PATCH', {'competitor': 403, None: 403},
                               {'message': 'Zmenená'})
        self.assertNotEqual(MessageTemplate.objects.get(pk=0).message, 'Zmenená')
        self.check_permissions(url, 'PATCH', {'strom': 200},
                               {'message': 'Zmenená'})
        self.assertEqual(MessageTemplate.objects.get(pk=0).message, 'Zmenená')


class TestFileUploadPermissions(APITestCase, PermissionTestMixin):
    '''cms/uploads'''

    URL_PREFIX = '/api/cms/uploads'

    fixtures = get_app_fixtures(['base', 'personal', 'user'])

    def setUp(self):
        self.create_users()
        self.upload = FileUpload.objects.create(file='uploads/test.pdf')

    def test_list_only_staff(self):
        '''the list would reveal files not linked from any page'''
        self.check_permissions(self.URL_PREFIX + '/', 'GET',
                               self.ONLY_STAFF_OK_RESPONSES)

    def test_detail_only_staff(self):
        '''ids are sequential, so detail must be closed too'''
        self.check_permissions(f'{self.URL_PREFIX}/{self.upload.pk}/', 'GET',
                               self.ONLY_STAFF_OK_RESPONSES)
