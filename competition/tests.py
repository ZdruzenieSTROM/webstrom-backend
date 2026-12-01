# pylint: disable=too-many-lines
import shutil
import tempfile
import zipfile
from datetime import date, datetime, timezone
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db.models import Count
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient, APITestCase

from competition import models
from competition.results import semester_results, series_results
from competition.utils import sum_methods
from competition.utils.validations import validate_points
from competition.views import (parse_corrected_solution_file_name,
                               parse_corrected_solution_name_parts)
from personal.models import Profile, School
from tests.test_utils import PermissionTestMixin, get_app_fixtures

series_expected_keys = [
    'id',
    'problems',
    'order',
    'deadline',
    'complete',
    'semester',
]

problem_expected_keys = [
    'id',
    'text',
    'order',
    'series',
]

results_row_expected_keys = [
    'rank_start',
    'rank_end',
    'rank_changed',
    'registration',
    'subtotal',
    'total',
    'solutions',
]

solution_expected_keys = [
    'points',
    'solution_pk',
    'problem_pk',
]

semester_expected_keys = [
    'id',
    'series_set',
    'year',
    'school_year',
    'start',
    'end',
    'season_code',
    'competition',
    'late_tags',
]


def series_assert_format(self, series):
    '''assert given series format'''
    for key in series_expected_keys:
        self.assertIn(key, series)
    self.assertEqual(len(series['problems']), 6)
    for key in problem_expected_keys:
        self.assertIn(key, series['problems'][0])


def results_row_assert_format(self, results_row, solutions_expected_count):
    '''assert given results_row format'''
    for key in results_row_expected_keys:
        self.assertIn(key, results_row)
    self.assertEqual(len(results_row['solutions']), solutions_expected_count)
    self.assertEqual(len(results_row['solutions'][0]), 6)
    for key in solution_expected_keys:
        self.assertIn(key, results_row['solutions'][0][0])


def semester_assert_format(self, semester):
    '''assert given semester format'''
    for key in semester_expected_keys:
        self.assertIn(key, semester)
    self.assertEqual(len(semester['series_set']), 2)
    series_assert_format(self, semester['series_set'][0])


class QueryCountMixin:
    '''Overuje, že počet SQL dotazov nerastie s počtom vrátených riadkov (N+1)'''

    def count_queries(self, url):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return len(queries), response.json()

    def assert_query_count_constant(self, url, min_rows, user_types=(None, 'strom')):
        for user_type in user_types:
            with self.subTest(user=user_type):
                # Nový objekt používateľa pre každý request ako v skutočnej prevádzke:
                # force_authenticate inak drží ten istý a jeho profil by sa načítal len raz
                self.get_client(user_type)
                small_count, _ = self.count_queries(url + '?limit=1')
                self.get_client(user_type)
                large_count, data = self.count_queries(url + '?limit=1000')
                self.assertGreaterEqual(len(data['results']), min_rows)
                self.assertEqual(small_count, large_count)


class TestSeries(APITestCase, PermissionTestMixin, QueryCountMixin):
    '''competition/series'''

    URL_PREFIX = '/api/competition/series'

    fixtures = get_app_fixtures([
        'base',
        'user',
        'personal',
        'competition'
    ])

    def setUp(self):
        self.create_users()

    def test_get_series_current(self):
        '''/current/0 format ok'''
        self.get_client()
        response = self.client.get(self.URL_PREFIX + '/current/0', {}, 'json')
        self.assertEqual(response.status_code, 200)
        series_assert_format(self, response.json())

    def test_problems_sorted_by_order(self):
        '''úlohy v sérii sú zoradené podľa poradia, nie podľa id'''
        series = models.Series.objects.get(pk=0)
        problems = list(series.problems.order_by('pk'))
        self.assertGreater(len(problems), 1)
        for i, problem in enumerate(problems):
            problem.order = len(problems) - i
            problem.save()
        self.get_client()
        for url in (self.URL_PREFIX + '/0', self.URL_PREFIX + '/'):
            with self.subTest(url=url):
                response = self.client.get(url, {}, 'json')
                self.assertEqual(response.status_code, 200)
                data = response.json()
                if isinstance(data, list):
                    data = next(s for s in data if s['id'] == 0)
                orders = [p['order'] for p in data['problems']]
                self.assertEqual(orders, sorted(orders))

    def test_list_query_count_does_not_grow_with_rows(self):
        '''series list nemá N+1 dotazy'''
        self.assert_query_count_constant(self.URL_PREFIX + '/', min_rows=10)

    def test_stats_returns_histogram_per_problem(self):
        '''/0/stats vráti štatistiky pre každú úlohu série'''
        self.get_client('strom')
        response = self.client.get(self.URL_PREFIX + '/0/stats', {}, 'json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()), 6)
        self.assertIn('histogram', response.json()[0])

    def test_get_series_specific(self):
        '''/0 format ok'''
        self.get_client()
        response = self.client.get(self.URL_PREFIX + '/0', {}, 'json')
        self.assertEqual(response.status_code, 200)
        series_assert_format(self, response.json())

    def test_get_series_result_specific(self):
        '''/0/results format ok'''
        self.get_client()
        response = self.client.get(self.URL_PREFIX + '/0/results', {}, 'json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(len(response.json()) > 0)
        results_row_assert_format(self, response.json()[0], 1)

    def test_permission_list(self):
        responses = {user_name: 200 for user_name in self.user_settings}
        responses[None] = 200
        self.check_permissions(self.URL_PREFIX+'/', 'GET', responses)

    def test_permission_retrieve(self):
        self.check_permissions(self.URL_PREFIX + '/',
                               'GET', self.PUBLIC_OK_RESPONSES, {})

    def test_permission_update(self):
        self.check_permissions(self.URL_PREFIX + '/0/',
                               'PATCH', self.ONLY_STROM_OK_RESPONSES,
                               {
                                   "semester": 1,
                                   "order": 1,
                                   "deadline": "2020-01-01T18:00:00Z"
                               })

    def test_permission_create(self):
        self.check_permissions(self.URL_PREFIX + '/',
                               'POST', self.ONLY_STROM_OK_RESPONSES,
                               {
                                   "semester": 1,
                                   "order": 1,
                                   "deadline": "2020-01-01T18:00:00Z"
                               })


class TestSemester(APITestCase, PermissionTestMixin, QueryCountMixin):
    '''competition/semester'''

    URL_PREFIX = '/api/competition/semester'

    fixtures = get_app_fixtures([
        'base',
        'user',
        'personal',
        'competition'
    ])

    def setUp(self):
        self.create_users()

    def test_get_semester_current(self):
        '''/current/0 format ok'''
        response = self.client.get(self.URL_PREFIX + '/current/0', {}, 'json')
        self.assertEqual(response.status_code, 200)
        semester_assert_format(self, response.json())

    def test_get_semester_specific(self):
        '''/0 format ok'''
        self.get_client()
        response = self.client.get(self.URL_PREFIX + '/0', {}, 'json')
        self.assertEqual(response.status_code, 200)
        semester_assert_format(self, response.json())

    def test_get_semster_result_specific(self):
        '''/0/results format ok'''
        self.get_client()
        response = self.client.get(self.URL_PREFIX + '/0/results', {}, 'json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(len(response.json()) > 0)
        results_row_assert_format(self, response.json()[0], 2)

    def test_list_query_count_does_not_grow_with_rows(self):
        '''semester list nemá N+1 dotazy'''
        self.assert_query_count_constant(self.URL_PREFIX + '/', min_rows=5)

    def test_results_query_count_does_not_grow_with_rows(self):
        '''výsledkovky sa počítajú pevným počtom dotazov, nie dotazom na každú bunku'''
        semester = models.Semester.objects.get(pk=0)
        with self.assertNumQueries(6):
            self.assertTrue(len(semester_results(semester)) > 1)
        series = semester.series_set.first()
        with self.assertNumQueries(3):
            self.assertTrue(len(series_results(series)) > 1)

    def test_update_permissions(self):
        ''' update permission OK '''
        self.check_permissions(self.URL_PREFIX + '/0/',
                               'PATCH', self.ONLY_STROM_OK_RESPONSES, {'year': 2})
        self.check_permissions(self.URL_PREFIX + '/10/',
                               'PATCH', self.ONLY_KRICKY_OK_RESPONSES, {'year': 2})

    def test_public_points_permission(self):
        self.check_permissions(self.URL_PREFIX + '/',
                               'GET', self.PUBLIC_OK_RESPONSES, {})
        self.check_permissions(self.URL_PREFIX + '/current/0',
                               'GET', self.PUBLIC_OK_RESPONSES, {})
        self.check_permissions(self.URL_PREFIX + '/0/results',
                               'GET', self.PUBLIC_OK_RESPONSES, {})

    def test_staff_only_points_permissions(self):
        self.check_permissions(self.URL_PREFIX + '/0/schools',
                               'GET', self.ONLY_STROM_OK_RESPONSES, {})
        self.check_permissions(self.URL_PREFIX + '/0/offline-schools',
                               'GET', self.ONLY_STROM_OK_RESPONSES, {})
        self.check_permissions(self.URL_PREFIX + '/0/invitations/30/20',
                               'GET', self.ONLY_STROM_OK_RESPONSES, {})
        self.check_permissions(self.URL_PREFIX + '/0/school-invitations/30/20',
                               'GET', self.ONLY_STROM_OK_RESPONSES, {})


class TestHiddenSemester(APITestCase, PermissionTestMixin):
    '''Skrytý (nezverejnený) semester'''

    fixtures = get_app_fixtures([
        'base',
        'user',
        'personal',
        'competition'
    ])

    def setUp(self):
        self.create_users()
        self.semester = models.Semester.objects.filter(competition=0).current()
        self.semester.is_public = False
        self.semester.save()
        self.series = self.semester.series_set.first()
        self.problem = models.Problem.objects.filter(
            series__semester=self.semester).first()

    @staticmethod
    def ids(response):
        data = response.json()
        results = data['results'] if isinstance(data, dict) else data
        return {item['id'] for item in results}

    def test_not_in_semester_list(self):
        '''skrytý semester nie je v zozname semestrov v zadaniach pre nikoho'''
        for user_type in [None, 'competitor', 'kricky', 'strom']:
            with self.subTest(user=user_type):
                response = self.get_client(user_type).get(
                    '/api/competition/semester-list/', {'competition': 0, 'limit': 1000})
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(self.semester.pk, self.ids(response))

    def test_not_current(self):
        '''skrytý semester sa neukáže ako aktuálny ani vedúcim'''
        for user_type in [None, 'competitor', 'strom']:
            with self.subTest(user=user_type):
                client = self.get_client(user_type)
                response = client.get('/api/competition/semester/current/0/')
                self.assertEqual(response.status_code, 200)
                self.assertNotEqual(response.json().get('id'), self.semester.pk)
                response = client.get('/api/competition/series/current/0/')
                if response.status_code == 200:
                    self.assertNotEqual(
                        response.json().get('semester'), self.semester.pk)

    def test_detail_only_for_editors(self):
        '''semester, séria a úloha skrytého semestra sú dostupné iba pre editorov'''
        urls = [
            f'/api/competition/semester/{self.semester.pk}/',
            f'/api/competition/series/{self.series.pk}/',
            f'/api/competition/problem/{self.problem.pk}/',
        ]
        expected = {None: 404, 'competitor': 404, 'kricky': 404, 'strom': 200}
        for url in urls:
            for user_type, status_code in expected.items():
                with self.subTest(url=url, user=user_type):
                    response = self.get_client(user_type).get(url)
                    self.assertEqual(response.status_code, status_code)

    def test_lists_hide_from_non_editors(self):
        '''zoznamy sérií a úloh neobsahujú skrytý semester pre ne-editorov'''
        for user_type, visible in [(None, False), ('competitor', False),
                                   ('kricky', False), ('strom', True)]:
            with self.subTest(user=user_type):
                client = self.get_client(user_type)
                series_ids = self.ids(client.get(
                    '/api/competition/series/', {'limit': 1000}))
                problem_ids = self.ids(client.get(
                    '/api/competition/problem/', {'limit': 1000}))
                self.assertEqual(self.series.pk in series_ids, visible)
                self.assertEqual(self.problem.pk in problem_ids, visible)

    def test_cannot_upload_solution(self):
        '''do úlohy skrytého semestra sa nedá odovzdať riešenie'''
        response = self.get_client('competitor').post(
            f'/api/competition/problem/{self.problem.pk}/upload-solution/', {})
        self.assertEqual(response.status_code, 404)


class TestAPISemester(APITestCase, PermissionTestMixin):
    '''competition/semester - Create all'''

    URL_PREFIX = '/api/competition/semester/'
    fixtures = PermissionTestMixin.get_basic_fixtures()

    def setUp(self):
        competition = models.Competition.objects.get(pk=0)
        self.semester = models.Semester.objects.create(
            competition=competition,
            school_year='2020/2021',
            season_code=1,
            start=datetime(2015, 6, 15, 23, 30, 1, tzinfo=timezone.utc),
            end=datetime(2016, 6, 15, 23, 30, 1, tzinfo=timezone.utc),
            year=44)
        self.create_users()

    def test_create_semester(self):
        data = {
            "year": 42,
            "school_year": "2017/2018",
            "start": "2017-10-02T22:00:00Z",
            "end": "2017-11-19T22:00:00Z",
            "season_code": 0,
            "competition": 0,
            "late_tags": []
        }
        self.check_permissions(self.URL_PREFIX,
                               'POST',
                               self.ONLY_STROM_OK_RESPONSES, data)
        self.assertEqual(models.Semester.objects.count(), 2)


class TestCompetition(APITestCase, PermissionTestMixin):
    '''competition/competition'''
    URL_PREFIX = '/api/competition/competition'

    fixtures = PermissionTestMixin.get_basic_fixtures()

    competition_expected_keys = [
        'name',
        'start_year',
        'description',
        'rules',
        'competition_type',
        'upcoming_or_current_event',
        'history_events',
        'min_years_until_graduation',
    ]

    def setUp(self):
        self.create_users()
        models.Event.objects.create(
            competition=models.Competition.objects.get(pk=1),
            year=44,
            school_year="2019/2020",
            start="2020-01-01T20:00:00+02:00",
            end="2020-06-01T20:00:00+02:00"
        )

    def competition_assert_format(self, comp, num_events):
        '''assert given competition format'''
        self.get_client()
        for key in self.competition_expected_keys:
            self.assertIn(key, comp)
        self.assertEqual(len(comp['history_events']), num_events)

    def test_get_competition_list(self):
        '''/ format OK'''
        self.get_client()
        response = self.client.get(self.URL_PREFIX + '/', {}, 'json')
        self.assertEqual(response.status_code, 200)

    def test_get_competition_detail(self):
        '''detail format OK'''
        response = self.client.get(self.URL_PREFIX + '/slug/strom', {}, 'json')
        self.assertEqual(response.status_code, 200)
        self.competition_assert_format(response.json(), 0)

        response = self.client.get(self.URL_PREFIX + '/slug/matik', {}, 'json')
        self.assertEqual(response.status_code, 200)
        self.competition_assert_format(response.json(), 1)

    def test_permission_list(self):
        '''list permission OK'''
        self.check_permissions(self.URL_PREFIX + '/',
                               'GET', self.PUBLIC_OK_RESPONSES)

    def test_permission_get(self):
        '''retrieve permission OK'''
        self.check_permissions(self.URL_PREFIX + '/slug/strom/',
                               'GET', self.PUBLIC_OK_RESPONSES)

    def test_permission_update(self):
        ''' update permission OK'''
        self.check_permissions(self.URL_PREFIX + '/0/', 'PUT',
                               self.ONLY_STROM_OK_RESPONSES,
                               {
                                   "id": 0,
                                   "name": "STROM",
                                   "slug": "strom",
                                   "start_year": 1976,
                                   "description": "popis",
                                   "rules": "# Pravidlá",
                                   "min_years_until_graduation": 0,
                                   "sites": [
                                       0
                                   ]
                               })

    def test_permission_create(self):
        ''' create permission OK'''
        self.check_permissions(self.URL_PREFIX + '/',
                               'POST', self.ALL_FORBIDDEN,
                               {'name': 'Ilegalna sutaz', 'start_year': 2020})


class TestSolution(APITestCase, PermissionTestMixin):
    '''competition/solution'''
    URL_PREFIX = '/api/competition/solution'

    fixtures = get_app_fixtures([
        'base',
        'competition',
        'personal',
        'user'
    ])

    def setUp(self):
        self.create_users()

    def test_add_positive_vote(self):
        ''' add_positive_vote OK'''
        self.check_permissions(self.URL_PREFIX + '/0/add-positive-vote/',
                               'POST',
                               self.ONLY_STROM_OK_RESPONSES, {})
        vote = models.Solution.objects.get(pk=0).vote
        self.assertEqual(vote, 1)

    def test_add_negative_vote(self):
        ''' add_negative_vote OK'''
        self.check_permissions(self.URL_PREFIX + '/0/add-negative-vote/',
                               'POST',
                               self.ONLY_STROM_OK_RESPONSES, {})
        vote = models.Solution.objects.get(pk=0).vote
        self.assertEqual(vote, -1)

    def test_remove_vote(self):
        ''' remove_vote OK'''
        models.Solution.objects.get(pk=0).set_vote(1)
        self.check_permissions(self.URL_PREFIX + '/0/remove-vote/',
                               'POST',
                               self.ONLY_STROM_OK_RESPONSES, {})
        vote = models.Solution.objects.get(pk=0).vote
        self.assertEqual(vote, 0)

    def test_list_only_staff(self):
        '''solution list is staff-only'''
        self.check_permissions(self.URL_PREFIX + '/', 'GET',
                               self.ONLY_STAFF_OK_RESPONSES)

    def test_update_only_staff(self):
        '''non-staff cannot change a score, staff can'''
        self.check_permissions(self.URL_PREFIX + '/0/', 'PATCH',
                               {'competitor': 403, None: 403}, {'score': 9})
        self.assertEqual(models.Solution.objects.get(pk=0).score, 3)
        self.check_permissions(self.URL_PREFIX + '/0/', 'PATCH',
                               {'strom': 200}, {'score': 9})
        self.assertEqual(models.Solution.objects.get(pk=0).score, 9)

    def test_staff_can_remove_solution_files(self):
        '''staff can clear solution and corrected_solution with null'''
        solution = models.Solution.objects.get(pk=0)
        solution.solution.name = 'solutions/riesenie.pdf'
        solution.corrected_solution.name = 'solutions/opravene.pdf'
        solution.save()
        self.check_permissions(self.URL_PREFIX + '/0/', 'PATCH',
                               {'strom': 200},
                               {'solution': None, 'corrected_solution': None})
        solution.refresh_from_db()
        self.assertFalse(solution.solution)
        self.assertFalse(solution.corrected_solution)

    def test_delete_denied_for_anonymous(self):
        '''anonymous delete is rejected'''
        response = self.get_client().delete(self.URL_PREFIX + '/0/')
        self.assertEqual(response.status_code, 403)
        self.assertTrue(models.Solution.objects.filter(pk=0).exists())

    def test_participant_reads_own_solution_through_problem(self):
        '''participant downloads own solution via problem, not solution list'''
        storage_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, storage_dir, ignore_errors=True)
        storage = models.private_storage
        original_location = storage._location  # pylint: disable=protected-access
        storage._location = storage_dir  # pylint: disable=protected-access
        storage.__dict__.pop('base_location', None)
        storage.__dict__.pop('location', None)

        def restore_storage():
            storage._location = original_location  # pylint: disable=protected-access
            storage.__dict__.pop('base_location', None)
            storage.__dict__.pop('location', None)
        self.addCleanup(restore_storage)

        solution = models.Solution.objects.get(pk=0)
        solution.solution.save('riesenie.pdf', SimpleUploadedFile(
            'riesenie.pdf', b'%PDF-1.4'), save=True)
        owner = get_user_model().objects.get(
            profile=solution.semester_registration.profile)
        owner.is_staff = False
        owner.save()
        client = APIClient()
        client.force_authenticate(user=owner)

        response = client.get(
            f'/api/competition/problem/{solution.problem_id}/my-solution/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response.streaming_content), b'%PDF-1.4')
        self.assertEqual(client.get(self.URL_PREFIX + '/').status_code, 403)


class TestCamp(APITestCase, PermissionTestMixin):
    '''competition/camp'''
    URL_PREFIX = '/api/competition/camp'

    fixtures = PermissionTestMixin.get_basic_fixtures()

    def setUp(self):
        self.create_users()
        self.event = models.Event.objects.create(
            competition=models.Competition.objects.get(pk=0),
            year=44,
            school_year='2019/2020',
            start='2019-09-01T20:00:00+02:00',
            end='2020-06-01T20:00:00+02:00'
        )
        self.camp = models.Camp.objects.create(
            event=self.event,
            additional_name='online',
            start=date(2020, 3, 14),
            end=date(2020, 3, 20),
            location='Chata pod Kriváňom',
        )
        models.CampLink.objects.create(
            camp=self.camp, title='Fotky', url='https://example.com/foto')

    def test_display_date(self):
        self.assertEqual(self.camp.display_date, '14. – 20. 3. 2020')
        self.camp.end = date(2020, 4, 2)
        self.assertEqual(self.camp.display_date, '14. 3. – 2. 4. 2020')
        self.camp.end = None
        self.assertEqual(self.camp.display_date, '14. 3. 2020')

        self.camp.end = date(2021, 1, 2)
        self.assertEqual(self.camp.display_date, '14. 3. 2020 – 2. 1. 2021')

    def test_display_date_text(self):
        camp = models.Camp(event=self.event, start=date(1995, 3, 1),
                           date_text='marec 1995')
        self.assertEqual(camp.display_date, 'marec 1995')
        self.assertEqual(models.Camp(event=self.event).display_date, '')

    def test_ordering_unknown_start_last(self):
        old = models.Camp.objects.create(
            event=self.event, date_text='niekedy v 80. rokoch')
        self.assertEqual(list(models.Camp.objects.all()), [self.camp, old])

    def test_list_default_ordering(self):
        old = models.Camp.objects.create(
            event=self.event, date_text='niekedy v 80. rokoch')
        same_start = models.Camp.objects.create(
            event=self.event, start=self.camp.start)
        response = self.get_client().get(self.URL_PREFIX + '/')
        self.assertEqual([c['id'] for c in response.json()],
                         [same_start.pk, self.camp.pk, old.pk])

    def test_list_format(self):
        response = self.get_client().get(self.URL_PREFIX + '/')
        self.assertEqual(response.status_code, 200)
        camp = response.json()[0]
        for key in ['id', 'event', 'additional_name', 'start', 'end', 'date_text',
                    'display_date', 'location', 'leaders', 'story',
                    'description', 'links']:
            self.assertIn(key, camp)
        self.assertEqual(camp['links'][0]['title'], 'Fotky')

    def test_filter_event_and_school_year(self):
        other_event = models.Event.objects.create(
            competition=models.Competition.objects.get(pk=0),
            year=45,
            school_year='2020/2021',
            start='2020-09-01T20:00:00+02:00',
            end='2021-06-01T20:00:00+02:00'
        )
        other_camp = models.Camp.objects.create(event=other_event)
        client = self.get_client()

        response = client.get(self.URL_PREFIX + '/', {'event': other_event.pk})
        self.assertEqual([c['id'] for c in response.json()], [other_camp.pk])

        response = client.get(self.URL_PREFIX + '/',
                              {'school_year': '2019/2020'})
        self.assertEqual([c['id'] for c in response.json()], [self.camp.pk])

        response = client.get(self.URL_PREFIX + '/',
                              {'competition': 0, 'school_year': '2020/2021'})
        self.assertEqual([c['id'] for c in response.json()], [other_camp.pk])

    def test_filter_competition(self):
        response = self.get_client().get(self.URL_PREFIX + '/', {'competition': 1})
        self.assertEqual(response.json(), [])
        response = self.get_client().get(self.URL_PREFIX + '/', {'competition': 0})
        self.assertEqual(len(response.json()), 1)

    def test_permission_list(self):
        self.check_permissions(self.URL_PREFIX + '/',
                               'GET', self.PUBLIC_OK_RESPONSES)

    def test_permission_retrieve(self):
        self.check_permissions(f'{self.URL_PREFIX}/{self.camp.pk}/',
                               'GET', self.PUBLIC_OK_RESPONSES)

    def test_permission_create(self):
        self.check_permissions(self.URL_PREFIX + '/', 'POST',
                               self.ONLY_STROM_OK_RESPONSES,
                               {
                                   'event': self.event.pk,
                                   'date_text': 'február 1998',
                                   'links': [{'title': 'Web', 'url': 'https://example.com'}],
                               })

    def test_permission_update(self):
        self.check_permissions(f'{self.URL_PREFIX}/{self.camp.pk}/', 'PATCH',
                               self.ONLY_STROM_OK_RESPONSES,
                               {'story': 'Pirátsky dej'})

    def test_update_replaces_links(self):
        client = self.get_client('strom')
        response = client.patch(
            f'{self.URL_PREFIX}/{self.camp.pk}/',
            {'links': [{'title': 'Video', 'url': 'https://example.com/video'}]},
            'json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(self.camp.links.values_list('title', flat=True)), ['Video'])

    def test_incomplete_links_preserve_existing(self):
        client = self.get_client('strom')
        response = client.patch(
            f'{self.URL_PREFIX}/{self.camp.pk}/',
            {'story': 'Nový dej', 'links': [{'title': 'Premenované'}]},
            'json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('links', response.json())
        self.camp.refresh_from_db()
        self.assertEqual(self.camp.story, '')
        self.assertEqual(
            list(self.camp.links.values_list('title', flat=True)), ['Fotky'])

    def test_end_before_start(self):
        client = self.get_client('strom')
        response = client.patch(
            f'{self.URL_PREFIX}/{self.camp.pk}/', {'end': '2020-03-01'}, 'json')
        self.assertEqual(response.status_code, 400)

    def test_camp_without_event(self):
        camp = models.Camp.objects.create(
            date_text='júl 1988', additional_name='letné')
        self.assertEqual(str(camp), 'Sústredenie - letné (júl 1988)')
        response = self.get_client().get(f'{self.URL_PREFIX}/{camp.pk}/')
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()['event'])
        # bez eventu môže sústredenie upravovať iba superuser
        self.check_permissions(f'{self.URL_PREFIX}/{camp.pk}/', 'PATCH',
                               self.ALL_FORBIDDEN, {'story': 'Dej'})

    def test_create_without_event_forbidden_for_staff(self):
        self.check_permissions(self.URL_PREFIX + '/', 'POST',
                               self.ALL_FORBIDDEN,
                               {'date_text': 'júl 1988'})

    def test_detach_event_forbidden_for_staff(self):
        self.check_permissions(f'{self.URL_PREFIX}/{self.camp.pk}/', 'PATCH',
                               self.ALL_FORBIDDEN, {'event': None})


class TestAdminSearch(TestCase):
    """Searching in admin changelists must not crash on FK search fields"""

    def setUp(self):
        user = get_user_model()(
            email='admin@example.com', is_staff=True, is_superuser=True)
        user.save()
        self.client.force_login(user)

    def test_search(self):
        for model in ('eventregistration', 'solution', 'comment'):
            with self.subTest(model=model):
                response = self.client.get(
                    reverse(f'admin:competition_{model}_changelist'),
                    {'q': 'matej'})
                self.assertEqual(response.status_code, 200)


class TestNegativePoints(SimpleTestCase):
    '''Záporné body za riešenie'''

    def test_validate_points_range(self):
        for value in (-9, -1, 0, 9):
            validate_points(value)
        for value in (-10, 10):
            with self.assertRaises(ValidationError):
                validate_points(value)

    def test_simple_sum_with_negative(self):
        self.assertEqual(sum_methods.series_simple_sum([5, -2, 3, 0]), 6)

    def test_weighted_points_bonus_only_from_positive(self):
        self.assertEqual(sum_methods.weighted_points(4, 2), 8)
        self.assertEqual(sum_methods.weighted_points(4, 0), 0)
        self.assertEqual(sum_methods.weighted_points(-3, 2), -3)
        self.assertEqual(sum_methods.weighted_points(-3, 1), -3)
        self.assertEqual(sum_methods.weighted_points(-3, 0), -3)

    def test_weighted_sum_with_negative(self):
        # zoradené: [9, 5, 3, 2, 0, -2], váhy [1, 2, 1, 1, 1, 0]
        self.assertEqual(
            sum_methods.series_general_weighted_sum(
                [3, -2, 9, 0, 5, 2], [1, 2, 1, 1, 1, 0]),
            9 + 10 + 3 + 2 + 0 - 2)
        # záporné body sa pri váhe 2 nenásobia
        self.assertEqual(
            sum_methods.series_general_weighted_sum(
                [-1, -4, -2, 3], [1, 1, 2, 1]),
            3 - 1 - 2 - 4)


class TestParseCorrectedSolutionFileName(TestCase):
    '''Parsovanie bodov z názvu opraveného riešenia'''

    fixtures = get_app_fixtures([
        'base',
        'competition',
        'personal',
        'user'
    ])

    def _file_name(self, points):
        solution = models.Solution.objects.get(pk=0)
        return (f'{points}-Meno-{solution.problem_id}'
                f'-{solution.semester_registration_id}.pdf'), solution

    def test_positive_points(self):
        file_name, solution = self._file_name(7)
        score, _, parsed = parse_corrected_solution_file_name(file_name)
        self.assertEqual(score, 7)
        self.assertEqual(parsed, solution)

    def test_negative_points(self):
        file_name, solution = self._file_name(-3)
        score, _, parsed = parse_corrected_solution_file_name(file_name)
        self.assertEqual(score, -3)
        self.assertEqual(parsed, solution)

    def test_out_of_range_points(self):
        file_name, _ = self._file_name(-10)
        with self.assertRaises(ValidationError):
            parse_corrected_solution_file_name(file_name)

    def test_negative_score_counted_as_zero_in_histogram(self):
        solution = models.Solution.objects.get(pk=0)
        zero_count_before = solution.problem.get_stats()['histogram'][0]['count']
        solution.score = -2
        solution.full_clean()
        solution.save()
        stats = solution.problem.get_stats()
        histogram = stats['histogram']
        self.assertEqual([item['score'] for item in histogram], list(range(10)))
        self.assertEqual(histogram[0]['count'], zero_count_before + 1)
        self.assertGreaterEqual(stats['mean'], 0)


PDF_CONTENT = (b'%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n'
               b'trailer\n<< /Root 1 0 R >>\n%%EOF\n')


def make_zip(files: dict) -> bytes:
    stream = BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return stream.getvalue()


class TestParseCorrectedSolutionName(SimpleTestCase):
    '''parse_corrected_solution_name_parts'''

    def test_basic(self):
        self.assertEqual(
            parse_corrected_solution_name_parts('5-JanNovak-12-34.pdf'), (5, 12, 34))

    def test_ignores_folders(self):
        self.assertEqual(
            parse_corrected_solution_name_parts('opravene/Do24Hodin/5-JanNovak-12-34.pdf'),
            (5, 12, 34))
        self.assertEqual(
            parse_corrected_solution_name_parts('opravene\\5-JanNovak-12-34.pdf'), (5, 12, 34))

    def test_uppercase_extension(self):
        self.assertEqual(
            parse_corrected_solution_name_parts('5-JanNovak-12-34.PDF'), (5, 12, 34))

    def test_dash_in_name(self):
        self.assertEqual(
            parse_corrected_solution_name_parts('5-JanaNovák-Kováčová-12-34.pdf'), (5, 12, 34))

    def test_does_not_strip_characters_from_ids(self):
        with self.assertRaisesMessage(ValidationError, '34_corrected'):
            parse_corrected_solution_name_parts('5-JanNovak-12-34_corrected.pdf')

    def test_too_few_parts(self):
        with self.assertRaisesMessage(ValidationError, 'nie je v správnom formáte'):
            parse_corrected_solution_name_parts('5-12-34.pdf')
        with self.assertRaisesMessage(ValidationError, 'nie je v správnom formáte'):
            parse_corrected_solution_name_parts('JanNovak-34.pdf')

    def test_without_score(self):
        with self.assertRaisesMessage(ValidationError, 'nie je v správnom formáte'):
            parse_corrected_solution_name_parts('JanNovak-12-34.pdf')
        with self.assertRaisesMessage(ValidationError, 'Prvá časť názvu (body) "Jana"'):
            parse_corrected_solution_name_parts('Do24Hodin/Jana-Kovacova-12-34.pdf')

    def test_only_extension(self):
        for file_name in ('.pdf', 'opravene/.pdf', '.PDF'):
            with self.assertRaisesMessage(ValidationError, 'nie je v správnom formáte'):
                parse_corrected_solution_name_parts(file_name)

    def test_negative_score(self):
        self.assertEqual(
            parse_corrected_solution_name_parts('Do24Hodin/-3-JanNovak-12-34.pdf'), (-3, 12, 34))

    def test_score_out_of_range(self):
        with self.assertRaises(ValidationError):
            parse_corrected_solution_name_parts('12-JanNovak-12-34.pdf')
        with self.assertRaises(ValidationError):
            parse_corrected_solution_name_parts('-10-JanNovak-12-34.pdf')


class TestUploadCorrectedSolutions(APITestCase, PermissionTestMixin):
    '''competition/problem/<pk>/upload-corrected'''
    # pylint: disable=too-many-public-methods

    fixtures = get_app_fixtures([
        'base',
        'user',
        'personal',
        'competition'
    ])

    def setUp(self):
        self.create_users()
        self.problem = (models.Problem.objects
                        .annotate(solution_count=Count('solution'))
                        .filter(solution_count__gte=2)
                        .order_by('pk')
                        .first())
        self.solutions = list(
            self.problem.solution_set.order_by('pk')[:2])
        for solution in self.solutions:
            solution.score = None
            solution.save()
        self.other_solution = (models.Solution.objects
                               .exclude(problem=self.problem)
                               .order_by('pk')
                               .first())

        self.storage_dir = tempfile.mkdtemp()
        storage = models.private_storage
        self.original_location = storage._location  # pylint: disable=protected-access
        storage._location = self.storage_dir  # pylint: disable=protected-access
        storage.__dict__.pop('base_location', None)
        storage.__dict__.pop('location', None)

    def tearDown(self):
        storage = models.private_storage
        storage._location = self.original_location  # pylint: disable=protected-access
        storage.__dict__.pop('base_location', None)
        storage.__dict__.pop('location', None)
        shutil.rmtree(self.storage_dir, ignore_errors=True)

    def url(self, problem=None):
        return f'/api/competition/problem/{(problem or self.problem).pk}/upload-corrected/'

    @staticmethod
    def name(solution, score=5):
        return f'{score}-JanNovak-{solution.problem_id}-{solution.semester_registration_id}.pdf'

    def upload(self, content: bytes, user='strom', filename='opravene.zip'):
        client = self.get_client(user)
        return client.post(
            self.url(),
            {'file': SimpleUploadedFile(filename, content)},
            format='multipart')

    def assert_nothing_saved(self):
        for solution in self.solutions:
            solution.refresh_from_db()
            self.assertIsNone(solution.score)
            self.assertFalse(solution.corrected_solution)

    def test_files_in_root(self):
        response = self.upload(make_zip({
            self.name(self.solutions[0], 5): PDF_CONTENT,
            self.name(self.solutions[1], 7): PDF_CONTENT,
        }))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(response.json()['uploaded']), 2)
        self.assertEqual(response.json()['skipped'], [])
        self.solutions[0].refresh_from_db()
        self.solutions[1].refresh_from_db()
        self.assertEqual(self.solutions[0].score, 5)
        self.assertEqual(self.solutions[1].score, 7)
        self.assertTrue(self.solutions[0].corrected_solution)

    def test_files_in_subfolders(self):
        response = self.upload(make_zip({
            'opravene/' + self.name(self.solutions[0], 3): PDF_CONTENT,
            'opravene/Do24Hodin/' + self.name(self.solutions[1], 4): PDF_CONTENT,
        }))
        self.assertEqual(response.status_code, 200, response.content)
        self.solutions[0].refresh_from_db()
        self.solutions[1].refresh_from_db()
        self.assertEqual(self.solutions[0].score, 3)
        self.assertEqual(self.solutions[1].score, 4)

    def test_uppercase_extension(self):
        response = self.upload(make_zip({
            self.name(self.solutions[0]).replace('.pdf', '.PDF'): PDF_CONTENT,
        }))
        self.assertEqual(response.status_code, 200, response.content)
        self.solutions[0].refresh_from_db()
        self.assertEqual(self.solutions[0].score, 5)

    def test_non_pdf_is_skipped(self):
        response = self.upload(make_zip({
            self.name(self.solutions[0]): PDF_CONTENT,
            'poznamky.txt': b'ahoj',
        }))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(response.json()['uploaded']), 1)
        self.assertEqual(response.json()['skipped'][0]['filename'], 'poznamky.txt')

    def test_metadata_ignored(self):
        response = self.upload(make_zip({
            self.name(self.solutions[0]): PDF_CONTENT,
            '__MACOSX/._' + self.name(self.solutions[0]): b'metadata',
            '.DS_Store': b'metadata',
        }))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['skipped'], [])

    def assert_only_first_saved(self, score=5):
        self.solutions[0].refresh_from_db()
        self.solutions[1].refresh_from_db()
        self.assertEqual(self.solutions[0].score, score)
        self.assertTrue(self.solutions[0].corrected_solution)
        self.assertIsNone(self.solutions[1].score)
        self.assertFalse(self.solutions[1].corrected_solution)

    def test_mix_saves_valid_and_reports_invalid(self):
        response = self.upload(make_zip({
            self.name(self.solutions[0]): PDF_CONTENT,
            f'5-JanNovak-{self.problem.pk}-abc.pdf': PDF_CONTENT,
        }))
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(len(data['uploaded']), 1)
        self.assertEqual(len(data['errors']), 1)
        self.assertIn('Posledná časť názvu (id registrácie)', data['errors'][0]['reason'])
        self.assert_only_first_saved()

    def test_only_invalid_files(self):
        response = self.upload(make_zip({
            f'5-JanNovak-{self.problem.pk}-abc.pdf': PDF_CONTENT,
            self.name(self.solutions[1]): b'toto nie je pdf',
        }))
        self.assertEqual(response.status_code, 400)
        data = response.json()
        self.assertIn('Nič sa neuložilo. Počet súborov s chybou: 2.', data['detail'])
        self.assertEqual(len(data['errors']), 2)
        self.assert_nothing_saved()

    def test_without_score_is_error(self):
        response = self.upload(make_zip({
            self.name(self.solutions[0]): PDF_CONTENT,
            self.name(self.solutions[1]).split('-', 1)[1]: PDF_CONTENT,
        }))
        self.assertEqual(response.status_code, 200, response.content)
        errors = response.json()['errors']
        self.assertEqual(len(errors), 1)
        self.assertIn('nie je v správnom formáte', errors[0]['reason'])
        self.assert_only_first_saved()

    def test_only_extension_is_error(self):
        response = self.upload(make_zip({
            self.name(self.solutions[0]): PDF_CONTENT,
            'opravene/.pdf': PDF_CONTENT,
        }))
        self.assertEqual(response.status_code, 200, response.content)
        errors = response.json()['errors']
        self.assertEqual(errors[0]['filename'], 'opravene/.pdf')
        self.assertIn('nie je v správnom formáte', errors[0]['reason'])
        self.assert_only_first_saved()

    def test_negative_score(self):
        response = self.upload(make_zip({
            'Do24Hodin/' + self.name(self.solutions[0], -3): PDF_CONTENT,
        }))
        self.assertEqual(response.status_code, 200, response.content)
        self.assert_only_first_saved(score=-3)

    def test_only_non_pdf_files(self):
        response = self.upload(make_zip({'poznamky.txt': b'ahoj', 'obrazok.png': b'png'}))
        self.assertEqual(response.status_code, 400)
        data = response.json()
        self.assertIn('nenašlo žiadne opravené riešenie', data['detail'])
        self.assertEqual(len(data['skipped']), 2)

    def test_empty_zip(self):
        response = self.upload(make_zip({}))
        self.assertEqual(response.status_code, 400)
        self.assertIn('nenašlo žiadne opravené riešenie', response.json()['detail'])

    def test_nested_zip(self):
        inner = make_zip({self.name(self.solutions[0]): PDF_CONTENT})
        response = self.upload(make_zip({'vnutorny.zip': inner}))
        self.assertEqual(response.status_code, 400)
        data = response.json()
        self.assertIn('ZIP v ZIPe', data['skipped'][0]['reason'])
        self.assert_nothing_saved()

    def test_file_for_other_problem(self):
        response = self.upload(make_zip({
            self.name(self.solutions[0]): PDF_CONTENT,
            self.name(self.other_solution): PDF_CONTENT,
        }))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('patrí k úlohe', response.json()['errors'][0]['reason'])
        self.assert_only_first_saved()
        self.other_solution.refresh_from_db()
        self.assertFalse(self.other_solution.corrected_solution)

    def test_duplicate_solution_saves_neither(self):
        response = self.upload(make_zip({
            self.name(self.solutions[1], 5): PDF_CONTENT,
            'iny/' + self.name(self.solutions[1], 6): PDF_CONTENT,
            self.name(self.solutions[0], 5): PDF_CONTENT,
        }))
        self.assertEqual(response.status_code, 200, response.content)
        errors = response.json()['errors']
        self.assertEqual(len(errors), 2)
        self.assertIn('Duplicitné riešenie', errors[0]['reason'])
        self.assert_only_first_saved()

    def test_fake_pdf(self):
        response = self.upload(make_zip({
            self.name(self.solutions[0]): PDF_CONTENT,
            self.name(self.solutions[1]): b'toto nie je pdf',
        }))
        self.assertEqual(response.status_code, 200, response.content)
        errors = response.json()['errors']
        self.assertEqual(len(errors), 1)
        self.assertIn('obsah nie je PDF', errors[0]['reason'])
        self.assert_only_first_saved()

    def test_unknown_registration(self):
        response = self.upload(make_zip({
            f'5-JanNovak-{self.problem.pk}-999999.pdf': PDF_CONTENT,
        }))
        self.assertEqual(response.status_code, 400)
        self.assertIn('Registrácia používateľa s id 999999 neexistuje',
                      response.json()['errors'][0]['reason'])

    def test_not_a_zip(self):
        response = self.upload(b'toto nie je zip', filename='opravene.zip')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['detail'], 'Priložený súbor nie je zip')

    def test_only_staff(self):
        content = make_zip({self.name(self.solutions[0]): PDF_CONTENT})
        self.assertEqual(self.upload(content, user='competitor').status_code, 403)
        self.assert_nothing_saved()


class TestProblem(APITestCase, PermissionTestMixin, QueryCountMixin):
    '''competition/problem'''

    URL_PREFIX = '/api/competition/problem'

    fixtures = get_app_fixtures([
        'base',
        'user',
        'personal',
        'competition'
    ])

    def setUp(self):
        self.create_users()

    def test_list_query_count_does_not_grow_with_rows(self):
        '''problem list nemá N+1 dotazy'''
        self.assert_query_count_constant(self.URL_PREFIX + '/', min_rows=50)


class TestCanModifyFilter(APITestCase, PermissionTestMixin):
    '''?can_modify=true vráti iba objekty, ktoré vie používateľ editovať'''

    fixtures = get_app_fixtures([
        'base',
        'user',
        'personal',
        'competition'
    ])

    def setUp(self):
        self.create_users()

    def get_results(self, url, user_type, params=None):
        response = self.get_client(user_type).get(url, params or {})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        return data['results'] if isinstance(data, dict) else data

    def assert_only_editable(self, url, model, user_type):
        user = getattr(self, f'{user_type}_user')
        results = self.get_results(url, user_type, {'can_modify': 'true'})
        self.assertTrue(len(results) > 0)
        for item in results:
            self.assertTrue(
                model.objects.get(pk=item['id']).can_user_modify(user),
                f'{url} returned non-editable object {item["id"]} for {user_type}')
        all_results = self.get_results(url, user_type)
        editable_count = sum(
            model.objects.get(pk=item['id']).can_user_modify(user)
            for item in all_results)
        self.assertEqual(len(results), editable_count)

    def test_competition(self):
        url = '/api/competition/competition/'
        for user_type in ['strom', 'kricky']:
            results = self.get_results(url, user_type, {'can_modify': 'true'})
            user = getattr(self, f'{user_type}_user')
            expected = {c.name for c in models.Competition.objects.all()
                        if c.can_user_modify(user)}
            self.assertSetEqual({c['name'] for c in results}, expected)

    def test_series(self):
        self.assert_only_editable(
            '/api/competition/series/', models.Series, 'strom')

    def test_problem(self):
        self.assert_only_editable(
            '/api/competition/problem/', models.Problem, 'strom')

    def test_semester(self):
        self.assert_only_editable(
            '/api/competition/semester/', models.Semester, 'strom')

    def test_kricky_does_not_see_strom_series(self):
        results = self.get_results(
            '/api/competition/series/', 'kricky', {'can_modify': 'true'})
        for item in results:
            self.assertTrue(models.Series.objects.get(pk=item['id'])
                            .can_user_modify(self.kricky_user))
        self.assertLess(len(results), models.Series.objects.count())

    def test_without_param_returns_everything(self):
        url = '/api/competition/series/'
        self.assertEqual(len(self.get_results(url, 'kricky')),
                         models.Series.objects.count())

    def test_non_staff_gets_empty(self):
        for user_type in ['competitor', None]:
            results = self.get_results(
                '/api/competition/series/', user_type, {'can_modify': 'true'})
            self.assertEqual(len(results), 0)

    def test_filter_modifiable_matches_can_user_modify(self):
        '''filter_modifiable musí dávať rovnaký výsledok ako can_user_modify'''
        model_classes = [
            models.Competition, models.Event, models.Semester, models.Series,
            models.Problem, models.Comment, models.EventRegistration,
            models.Solution, models.Publication, models.RegistrationLink,
        ]
        for user in [self.strom_user, self.kricky_user, self.competitior_user]:
            for model in model_classes:
                expected = {obj.pk for obj in model.objects.all()
                            if obj.can_user_modify(user)}
                actual = set(model.filter_modifiable(
                    model.objects.all(), user).values_list('pk', flat=True))
                self.assertSetEqual(
                    actual, expected, f'{model.__name__} / {user.email}')


class TestSemesterParticipantsPermissions(APITestCase, PermissionTestMixin):
    '''Zoznamy účastníkov obsahujú emaily, čítať ich môže iba vedúci súťaže'''

    fixtures = get_app_fixtures([
        'base',
        'user',
        'personal',
        'competition'
    ])

    def setUp(self):
        self.create_users()

    def test_read_only_for_own_organiser(self):
        semester_id = models.Solution.objects.get(pk=0).semester_registration.event_id
        for action_name in ('participants', 'participants-export'):
            url = f'/api/competition/semester/{semester_id}/{action_name}/'
            for method in ('get', 'head'):
                expected = {None: 403, 'competitor': 403, 'strom': 200, 'kricky': 403}
                for user_type, status in expected.items():
                    with self.subTest(url=url, method=method, user=user_type):
                        response = getattr(self.get_client(user_type), method)(url)
                        self.assertEqual(response.status_code, status)


class TestEventRegistrationPermissions(APITestCase, PermissionTestMixin):
    '''Registrácie obsahujú osobné údaje, čítať ich môže iba staff'''

    URL_PREFIX = '/api/competition/event-registration/'

    fixtures = get_app_fixtures([
        'base',
        'user',
        'personal',
        'competition'
    ])

    def setUp(self):
        self.create_users()
        # registrácia na súťaž skupiny strom
        self.registration = next(
            registration for registration in models.EventRegistration.objects.all()
            if registration.can_user_modify(self.strom_user))
        self.detail_url = f'{self.URL_PREFIX}{self.registration.pk}/'

    def test_read_only_for_staff(self):
        for url in (self.URL_PREFIX, self.detail_url):
            for method in ('get', 'head', 'options'):
                expected = {None: 403, 'competitor': 403, 'strom': 200, 'kricky': 200}
                for user_type, status in expected.items():
                    with self.subTest(url=url, method=method, user=user_type):
                        response = getattr(self.get_client(user_type), method)(url)
                        self.assertEqual(response.status_code, status)

    def test_participant_cannot_read_own_registration(self):
        user = self.competitior_user
        self.registration.profile.user = user
        self.registration.profile.save()
        client = self.get_client('competitor')
        self.assertEqual(client.get(self.detail_url).status_code, 403)

    def test_write_only_for_competition_organizer(self):
        data = {'school': self.registration.school_id}
        self.check_permissions(self.detail_url, 'PATCH', self.ONLY_STROM_OK_RESPONSES, data)
        for user_type in (None, 'competitor', 'kricky'):
            with self.subTest(user=user_type):
                response = self.get_client(user_type).delete(self.detail_url)
                self.assertEqual(response.status_code, 403)
        self.assertEqual(
            self.get_client('strom').delete(self.detail_url).status_code, 204)


class TestMyEventRegistrations(APITestCase, PermissionTestMixin):
    '''competition/event-registration/my: vlastné registrácie prihláseného používateľa'''

    URL = '/api/competition/event-registration/my/'

    fixtures = get_app_fixtures([
        'base',
        'user',
        'personal',
        'competition'
    ])

    def setUp(self):
        self.create_users()
        # registrácie si testy vytvárajú samy, nezávisle od obsahu fixtures
        self.school = School.objects.order_by('pk').first()
        self.grade = models.Grade.objects.order_by('pk').first()
        self.events = list(models.Event.objects.order_by('start', 'pk')[:4])
        self.assertEqual(len(self.events), 4)

    def make_profile(self, user, registration_count, name):
        profile = Profile.objects.create(
            first_name=name, last_name='Testovací', user=user,
            school=self.school, year_of_graduation=2030)
        for event in self.events[:registration_count]:
            models.EventRegistration.objects.create(
                profile=profile, school=self.school, grade=self.grade, event=event)
        return profile

    def expected_ids(self, profile):
        return list(models.EventRegistration.objects.filter(profile=profile)
                    .order_by('event__start', 'pk').values_list('pk', flat=True))

    def test_anonymous_is_denied(self):
        self.assertIn(self.get_client().get(self.URL).status_code, (401, 403))

    def test_user_without_profile_gets_empty_list(self):
        self.make_profile(None, 2, 'Bezpouzivatela')
        response = self.get_client('competitor').get(self.URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])

    def test_returns_only_own_registrations(self):
        own = self.make_profile(self.competitior_user, 3, 'Sutaziaci')
        other = self.make_profile(self.strom_user, 2, 'Veduci')
        # registrácie profilu bez používateľa sa nikomu nezobrazia
        self.make_profile(None, 4, 'Bezpouzivatela')
        for user_type, profile, foreign, count in (('competitor', own, other, 3),
                                                   ('strom', other, own, 2)):
            with self.subTest(user=user_type):
                response = self.get_client(user_type).get(self.URL)
                self.assertEqual(response.status_code, 200)
                data = response.json()
                ids = [registration['id'] for registration in data]
                self.assertEqual(len(ids), count)
                self.assertEqual(ids, self.expected_ids(profile))
                self.assertTrue(all(registration['profile']['id'] == profile.pk
                                    for registration in data))
                self.assertFalse(set(ids) & set(self.expected_ids(foreign)))
                self.assertEqual(
                    set(data[0]),
                    {'id', 'school', 'grade', 'profile', 'verbose_name', 'event'})
                # filtrovacie parametre sa ignorujú, vždy len vlastné registrácie
                filtered = self.get_client(user_type).get(
                    self.URL, {'profile': foreign.pk})
                self.assertEqual(filtered.status_code, 200)
                self.assertEqual(
                    [registration['id'] for registration in filtered.json()],
                    self.expected_ids(profile))

    def test_query_count_does_not_grow_with_rows(self):
        counts = []
        for registration_count in (1, 4):
            profile = self.make_profile(
                self.competitior_user, registration_count, f'Sutaziaci{registration_count}')
            client = self.get_client('competitor')
            with CaptureQueriesContext(connection) as queries:
                response = client.get(self.URL)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(response.json()), registration_count)
            counts.append(len(queries))
            # uvoľní používateľa pre ďalšie kolo (OneToOne na profil)
            Profile.objects.filter(pk=profile.pk).update(user=None)
        self.assertEqual(counts[0], counts[1])


class TestListQueryCounts(APITestCase, PermissionTestMixin, QueryCountMixin):
    '''Zoznamy, ktoré serializujú vnorené objekty, nemajú N+1 dotazy'''

    fixtures = get_app_fixtures([
        'base',
        'user',
        'personal',
        'competition'
    ])

    def setUp(self):
        self.create_users()

    def test_list_query_count_does_not_grow_with_rows(self):
        endpoints = [
            ('/api/competition/event-registration/', 50, ('strom',)),
            ('/api/competition/competition/', 10, (None, 'strom')),
            ('/api/competition/event/', 10, (None, 'strom')),
            ('/api/competition/publication/', 2, (None, 'strom')),
            ('/api/competition/problem-administration/', 50, ('strom',)),
        ]
        for url, min_rows, user_types in endpoints:
            with self.subTest(url=url):
                self.assert_query_count_constant(url, min_rows, user_types)


class TestOrganiserScope(APITestCase, PermissionTestMixin):
    '''Vedúci jednej súťaže nesmie čítať ani meniť dáta inej súťaže'''

    fixtures = get_app_fixtures([
        'base',
        'user',
        'personal',
        'competition'
    ])

    def setUp(self):
        self.create_users()
        # Riešenie 0 patrí do súťaže STROM, ktorej vedúcim je iba 'strom'
        self.solution = models.Solution.objects.get(pk=0)
        self.problem = self.solution.problem

    def assert_forbidden_for_other_organiser(self, method, url, body=None):
        client = self.get_client('kricky')
        response = getattr(client, method)(url, body or {}, format='json')
        self.assertEqual(response.status_code, 403, f'{method} {url}')

    def get_list(self, url, user_type):
        response = self.get_client(user_type).get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        return data['results'] if isinstance(data, dict) else data

    def test_other_organiser_is_forbidden(self):
        administration = f'/api/competition/problem-administration/{self.problem.pk}/'
        problem = f'/api/competition/problem/{self.problem.pk}/'
        solution = f'/api/competition/solution/{self.solution.pk}/'
        requests = [
            ('get', administration),
            ('patch', administration),
            ('delete', administration),
            ('post', administration + 'upload-points/'),
            ('get', problem + 'stats/'),
            ('get', problem + 'download-solutions/'),
            ('post', problem + 'upload-model-solution/'),
            ('post', problem + 'upload-corrected/'),
            ('get', solution),
            ('patch', solution),
            ('delete', solution),
        ]
        for method, url in requests:
            with self.subTest(method=method, url=url):
                self.assert_forbidden_for_other_organiser(method, url)
        self.assertTrue(models.Problem.objects.filter(pk=self.problem.pk).exists())
        self.assertTrue(models.Solution.objects.filter(pk=self.solution.pk).exists())

    def test_own_organiser_is_allowed(self):
        for url in (f'/api/competition/problem-administration/{self.problem.pk}/',
                    f'/api/competition/problem/{self.problem.pk}/stats/',
                    f'/api/competition/solution/{self.solution.pk}/'):
            with self.subTest(url=url):
                response = self.get_client('strom').get(url)
                self.assertEqual(response.status_code, 200)
        response = self.get_client('strom').delete(
            f'/api/competition/solution/{self.solution.pk}/')
        self.assertEqual(response.status_code, 204)

    def test_lists_contain_only_own_competitions(self):
        self.assertEqual(
            len(self.get_list('/api/competition/solution/', 'kricky')), 0)
        self.assertTrue(
            len(self.get_list('/api/competition/solution/', 'strom')) > 0)

        problems = self.get_list(
            '/api/competition/problem-administration/', 'kricky')
        own_series = {p['series']['id'] for p in problems}
        self.assertTrue(own_series)
        strom_competition = self.problem.series.semester.competition
        self.assertFalse(models.Series.objects.filter(
            pk__in=own_series, semester__competition=strom_competition).exists())

    def test_solution_create_requires_own_competition(self):
        body = {
            'problem': self.problem.pk,
            'semester_registration': self.solution.semester_registration_id,
        }
        self.check_permissions('/api/competition/solution/', 'POST',
                               {'kricky': 403, 'strom': 201}, body)

    def test_solution_cannot_be_moved_to_other_competition(self):
        other_problem = models.Problem.objects.filter(
            series__semester__competition=1).first()
        self.check_permissions(
            f'/api/competition/solution/{self.solution.pk}/', 'PATCH',
            {'strom': 403}, {'problem': other_problem.pk})
        self.solution.refresh_from_db()
        self.assertEqual(self.solution.problem_id, self.problem.pk)
