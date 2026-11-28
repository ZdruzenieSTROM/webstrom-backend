"""API contracts for nested list validation consumed by the admin frontend."""
from rest_framework import status
from rest_framework.test import APITestCase

from base.models import Site
from user.models import User


class ListValidationTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create(
            email='list-validation@example.com', is_staff=True, is_superuser=True)
        cls.site = Site.objects.create(name='strom')

    def setUp(self):
        self.client.force_authenticate(self.user)

    def post_payload(self):
        return {
            'caption': 'Post',
            'short_text': 'Summary',
            'visible_after': '2020-01-01T00:00:00Z',
            'visible_until': '2099-01-01T00:00:00Z',
            'sites': [self.site.pk],
            'links': [
                {'caption': 'First', 'url': '/'},
                {'caption': 'Second', 'url': '/second'},
            ],
        }

    def test_post_item_errors_keep_original_sparse_indices(self):
        payload = self.post_payload()
        payload['links'][1]['caption'] = 'x' * 26
        payload['links'].extend([
            {'caption': 'Third', 'url': '/third'},
            {'caption': 'y' * 26, 'url': '/fourth'},
        ])
        response = self.client.post('/api/cms/post/', payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        errors = response.json()['links']
        self.assertEqual(set(errors), {'1', '3'})
        for error in errors.values():
            self.assertIsInstance(error['caption'], list)
            self.assertTrue(error['caption'])

    def test_post_field_errors_remain_message_lists(self):
        payload = self.post_payload()
        payload['caption'] = 'x' * 51
        response = self.client.post('/api/cms/post/', payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIsInstance(response.json()['caption'], list)
        self.assertNotIn('links', response.json())

    def test_post_create_and_retrieve_keep_successful_link_arrays(self):
        response = self.client.post(
            '/api/cms/post/', self.post_payload(), format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIsInstance(response.json()['links'], list)
        self.assertEqual(len(response.json()['links']), 2)
        response = self.client.get(f"/api/cms/post/{response.json()['id']}/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsInstance(response.json()['links'], list)
        self.assertEqual(len(response.json()['links']), 2)

    def test_post_patch_returns_indexed_item_errors(self):
        created = self.client.post(
            '/api/cms/post/', self.post_payload(), format='json')
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        response = self.client.patch(
            f"/api/cms/post/{created.json()['id']}/",
            {'links': [{'caption': 'First', 'url': '/'}, {'caption': 'x' * 26}]},
            format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(set(response.json()['links']), {'1'})
        self.assertIsInstance(response.json()['links']['1']['caption'], list)

    def test_post_list_level_errors_remain_non_field_message_lists(self):
        payload = self.post_payload()
        payload['links'] = {}
        response = self.client.post('/api/cms/post/', payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIsInstance(response.json()['links']['non_field_errors'], list)

    def test_post_null_item_reports_its_index(self):
        payload = self.post_payload()
        payload['links'][0] = None
        response = self.client.post('/api/cms/post/', payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(set(response.json()['links']), {'0'})
        self.assertIsInstance(response.json()['links']['0'], list)

    def test_camp_link_errors_are_indexed(self):
        response = self.client.post('/api/competition/camp/', {'links': [
            {'title': 'First', 'url': 'https://example.com'},
            {'title': 'Second', 'url': 'invalid'},
        ]}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(set(response.json()['links']), {'1'})
        self.assertIsInstance(response.json()['links']['1']['url'], list)

    def test_camp_patch_still_requires_complete_link_objects(self):
        created = self.client.post('/api/competition/camp/', {}, format='json')
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        response = self.client.patch(
            f"/api/competition/camp/{created.json()['id']}/",
            {'links': [{'url': 'https://example.com'}]}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(set(response.json()['links']), {'0'})
        self.assertIsInstance(response.json()['links']['0']['title'], list)

    def test_camp_create_and_retrieve_keep_successful_link_arrays(self):
        links = [{'title': 'First', 'url': 'https://example.com'}]
        response = self.client.post(
            '/api/competition/camp/', {'links': links}, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIsInstance(response.json()['links'], list)
        self.assertEqual(len(response.json()['links']), 1)
        response = self.client.get(f"/api/competition/camp/{response.json()['id']}/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsInstance(response.json()['links'], list)
        self.assertEqual(len(response.json()['links']), 1)
