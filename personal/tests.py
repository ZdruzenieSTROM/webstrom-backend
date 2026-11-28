from django.contrib import admin
from django.db.models import ProtectedError
from django.test import RequestFactory, TestCase
from rest_framework import status
from rest_framework.test import APITestCase

from competition.models import EventRegistration
from personal.models import County, District, Profile, School
from personal.serializers import (CountySerializer, DistrictSerializer,
                                  SchoolSerializer)
from tests.test_utils import PermissionTestMixin, get_app_fixtures
from user.models import User


class TestProfile(TestCase):

    def setUp(self):
        county = County.objects.create(name="Testovací kraj")
        district = District.objects.create(
            name="Testovací okres", county=county)
        School.objects.create(name="Testovacia škola", district=district)

    # def test_create_user_without_profile(self):
    #     user = User()
    #     user.save()

    #     self.assertTrue(hasattr(user, 'profile'),
    #                     msg="Profile pre Usera nebol vytvorený automaticky.")


class TestCounty(TestCase):
    '''
    county create
    '''

    def setUp(self):
        return County.objects.create(name='Testovaci kraj')

    def test_county_check_title(self):
        mod = self.setUp()
        self.assertTrue(isinstance(mod, County))
        self.assertEqual(str(mod), 'Testovaci kraj')


class CountyViewsTest(APITestCase):
    '''
    personal/counties
    '''

    def setUp(self):
        self.counties = [County.objects.create(name="Košický kraj"),
                         County.objects.create(name="Prešovský kraj"),
                         County.objects.create(name="Bratislavský kraj")]

    URL_PREFIX = '/api/personal/counties'

    def test_can_browse_all_counties(self):
        response = self.client.get(self.URL_PREFIX, {}, 'json')

        self.assertEqual(status.HTTP_200_OK, response.status_code)
        self.assertEqual(len(self.counties), len(response.data))

        for county in self.counties:
            self.assertIn(
                CountySerializer(instance=county).data,
                response.data
            )


class TestDistrict(TestCase):
    '''
    district create
    '''

    def setUp(self):
        county = County.objects.create(name="Testovací kraj")
        return District.objects.create(name='Testovaci okres', county=county)

    def test_district_check_title(self):
        mod = self.setUp()
        self.assertTrue(isinstance(mod, District))
        self.assertEqual(str(mod), 'Testovaci okres')


class DistrictViewsTest(APITestCase):
    '''
    personal/district
    '''

    def setUp(self):
        county1 = County.objects.create(name="Košický kraj")
        county2 = County.objects.create(name="Prešovský kraj")
        self.districts = [District.objects.create(name="Gelnica", county=county1),
                          District.objects.create(
                              name="Rožňava", county=county1),
                          District.objects.create(name="Sabinov", county=county2)]

    URL_PREFIX = '/api/personal/districts'

    def test_can_browse_all_districts(self):
        response = self.client.get(self.URL_PREFIX, {}, 'json')

        self.assertEqual(status.HTTP_200_OK, response.status_code)
        self.assertEqual(len(self.districts), len(response.data))

        for district in self.districts:
            self.assertIn(
                DistrictSerializer(instance=district).data,
                response.data
            )

    def test_filter_districts(self):
        response = self.client.get(self.URL_PREFIX, {'county': self.districts[0].county_id}, 'json')

        self.assertEqual(status.HTTP_200_OK, response.status_code)
        self.assertEqual(2, len(response.data))

        for district in self.districts[:2]:
            self.assertIn(
                DistrictSerializer(instance=district).data,
                response.data
            )

        response = self.client.get(self.URL_PREFIX, {'county': self.districts[2].county_id}, 'json')

        self.assertEqual(status.HTTP_200_OK, response.status_code)
        self.assertEqual(1, len(response.data))
        self.assertIn(
            DistrictSerializer(instance=self.districts[2]).data,
            response.data
        )


class TestSchoolWithoutAddress(TestCase):
    '''
    school without address create
    '''

    def setUp(self):
        county = County.objects.create(name="Testovací kraj")
        district = District.objects.create(
            name="Testovací okres", county=county)
        return School.objects.create(name='Gymnázium, Poštová 9', district=district)

    def test_school_check_title(self):
        mod = self.setUp()
        self.assertTrue(isinstance(mod, School))
        self.assertEqual(str(mod), 'Gymnázium, Poštová 9')


class TestSchoolWithAddress(TestCase):
    '''
    school with address create
    '''

    def setUp(self):
        county = County.objects.create(name="Testovací kraj")
        district = District.objects.create(
            name="Testovací okres", county=county)
        return School.objects.create(
            name='Gymnázium',
            district=district,
            street='Poštová 9',
            city='Košice',
            zip_code='04001'
        )

    def test_school_check_title(self):
        mod = self.setUp()
        self.assertTrue(isinstance(mod, School))
        self.assertEqual(str(mod), 'Gymnázium, Poštová 9, Košice')

    def test_printable_zip_code(self):
        mod = self.setUp()
        self.assertTrue(isinstance(mod, School))
        self.assertEqual(mod.printable_zip_code, '040 01')

    def test_stitok(self):
        mod = self.setUp()
        self.assertTrue(isinstance(mod, School))
        self.assertEqual(
            mod.stitok, '\\stitok{Gymnázium}{Košice}{040 01}{Poštová 9}')


class SchoolViewsTest(APITestCase):
    '''
    personal/school
    '''

    def setUp(self):
        county = County.objects.create(name="Košický kraj")
        district1 = District.objects.create(name="Košice I", county=county)
        district2 = District.objects.create(name="Košice IV", county=county)
        self.schools = [
            School.objects.create(
                name='Gymnázium',
                district=district1,
                street='Poštová 9',
                city='Košice',
                zip_code='04001'
            ),
            School.objects.create(
                name='Gymnázium',
                district=district2,
                street='Alejová 1',
                city='Košice',
                zip_code='04149'
            ),
            School.objects.create(
                name='Gymnázium',
                district=district2,
                street='Opatovská cesta 7',
                city='Košice',
                zip_code='04001'
            )
        ]

    URL_PREFIX = '/api/personal/schools'

    def test_can_browse_all_schools(self):
        response = self.client.get(self.URL_PREFIX, {}, 'json')

        self.assertEqual(status.HTTP_200_OK, response.status_code)
        self.assertEqual(len(self.schools), len(response.data))

        for school in self.schools:
            self.assertIn(
                SchoolSerializer(instance=school).data,
                response.data
            )

    def test_filter_schools(self):
        response = self.client.get(
            self.URL_PREFIX, {'district': self.schools[0].district_id}, 'json')

        self.assertEqual(status.HTTP_200_OK, response.status_code)
        self.assertEqual(1, len(response.data))
        self.assertIn(
            SchoolSerializer(instance=self.schools[0]).data,
            response.data
        )

        response = self.client.get(
            self.URL_PREFIX, {'district': self.schools[1].district_id}, 'json')

        self.assertEqual(status.HTTP_200_OK, response.status_code)
        self.assertEqual(2, len(response.data))

        for school in self.schools[1:]:
            self.assertIn(
                SchoolSerializer(instance=school).data,
                response.data
            )

    def test_search_schools(self):
        response = self.client.get(
            self.URL_PREFIX + '/?search=Opatov', {}, 'json')

        self.assertEqual(status.HTTP_200_OK, response.status_code)
        self.assertEqual(1, len(response.data))
        self.assertIn(
            SchoolSerializer(instance=self.schools[2]).data,
            response.data
        )

        response = self.client.get(
            self.URL_PREFIX + '/?search=Gym', {}, 'json')

        self.assertEqual(status.HTTP_200_OK, response.status_code)
        self.assertEqual(3, len(response.data))

        for school in self.schools:
            self.assertIn(
                SchoolSerializer(instance=school).data,
                response.data
            )

        response = self.client.get(
            self.URL_PREFIX + '/?search=ová', {}, 'json')

        self.assertEqual(status.HTTP_200_OK, response.status_code)
        self.assertEqual(2, len(response.data))

        for school in self.schools[:2]:
            self.assertIn(
                SchoolSerializer(instance=school).data,
                response.data
            )


class SchoolPermissionsTest(APITestCase, PermissionTestMixin):
    '''personal/schools'''

    URL_PREFIX = '/api/personal/schools'
    SCHOOL_CODE = '030775396'

    fixtures = get_app_fixtures(['base', 'personal', 'user'])

    def setUp(self):
        self.create_users()

    def test_list_is_public(self):
        '''the registration form lists schools logged out'''
        self.check_permissions(self.URL_PREFIX + '/', 'GET',
                               self.PUBLIC_OK_RESPONSES)

    def test_update_only_staff(self):
        '''non-staff cannot edit a school, staff can'''
        url = f'{self.URL_PREFIX}/{self.SCHOOL_CODE}/'
        self.check_permissions(url, 'PATCH', {'competitor': 403, None: 403},
                               {'name': 'Zmenená'})
        self.assertNotEqual(
            School.objects.get(code=self.SCHOOL_CODE).name, 'Zmenená')
        self.check_permissions(url, 'PATCH', {'strom': 200},
                               {'name': 'Zmenená'})
        self.assertEqual(
            School.objects.get(code=self.SCHOOL_CODE).name, 'Zmenená')

    def test_delete_denied_for_anonymous(self):
        '''anonymous delete is rejected'''
        response = self.get_client().delete(
            f'{self.URL_PREFIX}/{self.SCHOOL_CODE}/')
        self.assertEqual(response.status_code, 403)
        self.assertTrue(School.objects.filter(code=self.SCHOOL_CODE).exists())


class ProfileDeletionTest(APITestCase, PermissionTestMixin):
    '''Profil sa nedá zmazať cez API, iba superuserom v Django admine'''

    fixtures = get_app_fixtures(['base', 'user', 'personal', 'competition'])

    def setUp(self):
        self.create_users()
        self.profile = EventRegistration.objects.first().profile

    def test_delete_not_allowed_through_api(self):
        superuser = User.objects.get(pk=1)
        for user in (User.objects.get(email='strom@strom.sk'), superuser):
            with self.subTest(user=user.email):
                self.client.force_authenticate(user=user)
                response = self.client.delete(
                    f'/api/personal/profiles/{self.profile.pk}/')
                self.assertEqual(response.status_code, 405)
        self.assertTrue(Profile.objects.filter(pk=self.profile.pk).exists())

    def test_profile_with_registrations_is_protected(self):
        with self.assertRaises(ProtectedError):
            self.profile.delete()

    def test_only_superuser_can_delete_in_admin(self):
        model_admin = admin.site._registry[Profile]  # pylint: disable=protected-access
        request = RequestFactory().get('/')
        request.user = User.objects.get(email='strom@strom.sk')
        self.assertFalse(model_admin.has_delete_permission(request))
        request.user = User.objects.get(pk=1)
        self.assertTrue(model_admin.has_delete_permission(request))
