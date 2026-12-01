# pylint:disable=too-many-lines

import csv
import json
import posixpath
import zipfile
from dataclasses import dataclass
from io import BytesIO
from operator import itemgetter
from typing import Optional

from django.core.exceptions import ValidationError as CoreValidationError
from django.core.files import File
# pylint: disable=unused-argument
from django.db.models import Prefetch
from django.db.models.manager import BaseManager
from django.http import FileResponse, Http404, HttpResponse
from django_filters import (BooleanFilter, CharFilter, Filter, FilterSet,
                            ModelChoiceFilter)
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import exceptions, filters, mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.utils.urls import replace_query_param

from base.emails import send_bulk_html_emails
from base.utils import mime_type
from competition.filters import (CanUserModifyFilter, UnaccentSearchFilter,
                                 UpcomingFilter)
from competition.models import (SERIES_SUM_METHODS, Camp, Comment,
                                Competition,
                                CompetitionType, Event, EventRegistration,
                                Grade, LateTag, Problem, Publication,
                                PublicationType, Semester, Series, Solution,
                                Vote)
from competition.permissions import (CommentPermission,
                                     CompetitionOrganiserPermission,
                                     CompetitionRestrictedPermission,
                                     EventRegistrationPermission,
                                     ProblemPermission)
from competition.results import (FreezingNotClosedResults,
                                 UserHasInvalidSchool, freeze_semester_results,
                                 freeze_series_results,
                                 generate_praticipant_invitations,
                                 semester_results, series_results)
from competition.serializers import (CampSerializer, CommentSerializer,
                                     CompetitionSerializer,
                                     CompetitionTypeSerializer,
                                     EventRegistrationReadSerializer,
                                     EventRegistrationWriteSerializer,
                                     EventSerializer, GradeSerializer,
                                     LateTagSerializer, ProblemSerializer,
                                     ProblemWithSolutionsSerializer,
                                     PublicationSerializer,
                                     PublicationTypeSerializer,
                                     SemesterSerializer,
                                     SemesterWithProblemsSerializer,
                                     SeriesWithProblemsSerializer,
                                     SolutionSerializer)
from competition.utils.validations import (MAX_POINTS, MIN_POINTS,
                                           validate_points)
from personal.models import Profile, School
from personal.serializers import ProfileExportSerializer, SchoolSerializer


CORRECTED_SOLUTION_NAME_FORMAT = 'BODY-MENO-ID_ULOHY-ID_REGISTRACIE.pdf'


def parse_corrected_solution_name_parts(file_name: str) -> tuple[int, int, int]:
    base_name = posixpath.basename(file_name.replace('\\', '/'))
    stem = base_name[:-len('.pdf')] if base_name.lower().endswith('.pdf') else base_name
    # a negative score starts with "-", which is also the separator of the name parts
    negative_score = stem.startswith('-')
    parts = stem[1:].split('-') if negative_score else stem.split('-')
    if negative_score:
        parts[0] = '-' + parts[0]

    if len(parts) < 4:
        raise CoreValidationError(
            f'Názov súboru "{base_name}" nie je v správnom formáte. '
            f'Očakáva sa formát "{CORRECTED_SOLUTION_NAME_FORMAT}".'
        )

    try:
        score = int(parts[0])
    except ValueError as e:
        raise CoreValidationError(
            f'Prvá časť názvu (body) "{parts[0]}" musí byť celé číslo '
            f'v rozsahu {MIN_POINTS} až {MAX_POINTS}.'
        ) from e
    validate_points(score)

    try:
        problem_pk = int(parts[-2])
    except ValueError as e:
        raise CoreValidationError(
            f'Predposledná časť názvu (id úlohy) "{parts[-2]}" musí byť celé číslo.'
        ) from e

    try:
        registration_pk = int(parts[-1])
    except ValueError as e:
        raise CoreValidationError(
            f'Posledná časť názvu (id registrácie) "{parts[-1]}" musí byť celé číslo.'
        ) from e

    return score, problem_pk, registration_pk


def get_solution_for_corrected_file(problem_pk: int, registration_pk: int) -> Solution:
    try:
        return Solution.objects.select_related('semester_registration').get(
            semester_registration_id=registration_pk,
            problem_id=problem_pk
        )
    except Solution.DoesNotExist as e:
        if not EventRegistration.objects.filter(pk=registration_pk).exists():
            raise CoreValidationError(
                f'Registrácia používateľa s id {registration_pk} neexistuje.'
            ) from e
        raise CoreValidationError(
            f'Riešenie pre registráciu používateľa s id {registration_pk} '
            f'a úlohu s id {problem_pk} neexistuje.'
        ) from e


def optimize_problem_queryset(queryset, user):
    """
    Pridá k querysetu úloh všetko, čo ProblemSerializer potrebuje,
    aby sa pri zoznamoch nerobili dotazy pre každú úlohu.
    """
    # Count v with_solution_counts robí GROUP BY a Django vtedy ignoruje
    # Meta.ordering, preto poradie úloh treba určiť explicitne
    queryset = Problem.with_solution_counts(queryset).order_by(
        'series', 'order'
    ).prefetch_related(
        Prefetch('comment_set', queryset=Comment.objects.all()),
    )
    if user.is_authenticated and hasattr(user, 'profile'):
        queryset = queryset.prefetch_related(
            Prefetch(
                'solution_set',
                queryset=Solution.objects.filter(
                    semester_registration__profile=user.profile
                ).select_related('late_tag').order_by('-uploaded_at'),
                to_attr='user_solutions'
            )
        )
    return queryset


def optimize_event_queryset(queryset):
    """
    Pridá k querysetu akcií všetko, čo EventSerializer potrebuje. 'semester' je tu kvôli
    str(event), ktorý inak pre každú akciu dotazom zisťuje, či je to semester.
    """
    return queryset.select_related(
        'competition', 'semester', 'registration_link'
    ).prefetch_related('publication_set', 'galleries')


def parse_corrected_solution_file_name(file_name: str):
    score, problem_pk, registration_pk = parse_corrected_solution_name_parts(
        file_name)
    solution = get_solution_for_corrected_file(problem_pk, registration_pk)
    return score, solution.semester_registration, solution


@dataclass
class CorrectedSolutionFile:
    filename: str
    score: int
    solution: Solution


def _file_issue(filename: str, reason: str) -> dict:
    return {'filename': filename, 'reason': reason}


def _is_archive_metadata(path: str) -> bool:
    base_name = posixpath.basename(path)
    return (
        path.startswith('__MACOSX/')
        or '/__MACOSX/' in path
        or base_name.startswith('._')
        or base_name.lower() in ('.ds_store', 'thumbs.db')
    )


def _validate_corrected_solution_file(
        archive: zipfile.ZipFile, info: zipfile.ZipInfo, problem: Problem) -> CorrectedSolutionFile:
    score, problem_pk, registration_pk = parse_corrected_solution_name_parts(
        info.filename)
    if problem_pk != problem.pk:
        raise CoreValidationError(
            f'Súbor patrí k úlohe s id {problem_pk}, '
            f'ale nahrávaš opravené riešenia k úlohe s id {problem.pk}.'
        )
    solution = get_solution_for_corrected_file(problem_pk, registration_pk)

    with archive.open(info) as corrected_solution:
        head = corrected_solution.read(2048)
    if mime_type(File(BytesIO(head))) != 'application/pdf':
        raise CoreValidationError(
            'Súbor má koncovku .pdf, ale jeho obsah nie je PDF.')

    return CorrectedSolutionFile(info.filename, score, solution)


def _save_corrected_solution(archive: zipfile.ZipFile, item: CorrectedSolutionFile):
    with archive.open(item.filename) as corrected_solution:
        item.solution.score = item.score
        item.solution.corrected_solution = File(
            corrected_solution, name=posixpath.basename(item.filename))
        item.solution.full_clean()
        item.solution.save()


def collect_corrected_solutions(archive: zipfile.ZipFile, problem: Problem):
    errors: list[dict] = []
    skipped: list[dict] = []
    files_by_solution: dict[int, list[CorrectedSolutionFile]] = {}

    for info in archive.infolist():
        path = info.filename.replace('\\', '/')
        base_name = posixpath.basename(path)
        if info.is_dir() or not base_name or _is_archive_metadata(path):
            continue

        if base_name.lower().endswith('.zip'):
            skipped.append(_file_issue(
                info.filename,
                'ZIP v ZIPe nie je podporovaný, rozbaľ ho a nahraj PDF súbory priamo.'))
            continue

        if not base_name.lower().endswith('.pdf'):
            skipped.append(_file_issue(info.filename, 'Nie je PDF, preskočené.'))
            continue

        try:
            corrected_file = _validate_corrected_solution_file(
                archive, info, problem)
        except CoreValidationError as exc:
            errors.append(_file_issue(info.filename, ' '.join(exc.messages)))
            continue

        files_by_solution.setdefault(
            corrected_file.solution.pk, []).append(corrected_file)

    corrected: list[CorrectedSolutionFile] = []
    for files in files_by_solution.values():
        if len(files) > 1:
            filenames = ', '.join(f'"{file.filename}"' for file in files)
            errors.extend(_file_issue(
                file.filename,
                f'Duplicitné riešenie - to isté riešenie je v súboroch {filenames}. '
                'Neuložil sa ani jeden.') for file in files)
            continue
        corrected.append(files[0])

    return corrected, errors, skipped


class ModelViewSetWithSerializerContext(viewsets.ModelViewSet):

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context.update({"request": self.request})
        return context


class CompetitionViewSet(mixins.RetrieveModelMixin,
                         mixins.UpdateModelMixin,
                         mixins.ListModelMixin,
                         viewsets.GenericViewSet):
    """Naše aktivity"""
    class CompetitionFilterSet(FilterSet):
        competition_type_exclude = ModelChoiceFilter(
            field_name='competition_type',
            queryset=CompetitionType.objects.all(),
            exclude=True
        )

        class Meta:
            model = Competition
            fields = ['slug', 'sites', 'competition_type']

    queryset = Competition.objects.all()
    serializer_class = CompetitionSerializer
    permission_classes = (CompetitionRestrictedPermission,)
    filter_backends = [DjangoFilterBackend,
                       UnaccentSearchFilter, filters.OrderingFilter,
                       CanUserModifyFilter]
    filterset_class = CompetitionFilterSet
    search_fields = ['name']
    ordering_fields = ['name', 'start_year', 'competition_type']
    ordering = ['start_year']

    def get_queryset(self):
        return super().get_queryset().select_related('competition_type').prefetch_related(
            'sites',
            Prefetch('event_set', queryset=optimize_event_queryset(Event.objects.all())),
        )

    @action(detail=False, url_path=r'slug/(?P<slug>\w+)')
    def slug(self, request: Request, slug: str = None) -> Response:
        try:
            competition: Competition = self.get_queryset().get(slug=slug)

            return Response(
                CompetitionSerializer(competition, many=False).data
            )

        except Competition.DoesNotExist as exc:
            raise Http404 from exc


class CompetitionTypeViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = CompetitionType.objects.all()
    serializer_class = CompetitionTypeSerializer


class CommentViewSet(
    mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet
):
    """Komentáre(otázky) k úlohám"""
    queryset = Comment.objects.all()
    serializer_class = CommentSerializer
    permission_classes = (CommentPermission, )

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context.update({"request": self.request})
        return context

    @action(methods=['post'], detail=True)
    def publish(self, request, pk=None):
        """Publikovanie, teda zverejnenie komentára"""
        comment: Comment = self.get_object()
        comment.publish()

        send_bulk_html_emails(
            [comment.posted_by.email],
            'competition/emails/comment_published',
            'Zverejnený komentár',
            {
                'comment': comment.text,
                'problem': comment.problem.verbose_name()
            })

        emails = [user.email for user in comment.problem.get_users_in_comment_thread(
        ) if user != comment.posted_by]
        send_bulk_html_emails(
            emails,
            'competition/emails/comment_added_to_problem',
            'Zverejnený komentár',
            {
                'problem': comment.problem.verbose_name(),
                'from_stuff': comment.from_staff,
                'comment': comment.text,
                'user': comment.posted_by.profile.get_full_name()
            }
        )

        comment.save()

        return Response("Komentár bol publikovaný.", status=status.HTTP_200_OK)

    @action(methods=['post'], detail=True)
    def hide(self, request, pk=None):
        """Skrytie komentára"""
        comment: Comment = self.get_object()
        comment.hide(message=request.data.get('hidden_response'))
        send_bulk_html_emails(
            [comment.posted_by.email],
            'competition/emails/comment_hidden',
            'Skrytý komentár',
            context={
                'comment': comment.text,
                'problem': comment.problem.verbose_name(),
                'response': comment.hidden_response
            })
        comment.save()

        return Response("Komentár bol skrytý.", status=status.HTTP_200_OK)

    @action(methods=['post'], detail=True)
    def edit(self, request, pk=None):
        """Upravenie existujúceho komentára"""
        comment = self.get_object()
        comment.change_text(request.data['text'])
        comment.save()

        return Response("Komentár bol upravený.", status=status.HTTP_200_OK)


class ProblemViewSet(ModelViewSetWithSerializerContext):
    """
    Obsluhuje API endpoint pre Úlohy
    """
    class ProblemFilterSet(FilterSet):
        competition = Filter(
            field_name='series__semester__competition')
        semester = Filter(
            field_name='series__semester'
        )

        class Meta:
            model = Problem
            fields = ['order', 'series']

    queryset = Problem.objects.all()
    serializer_class = ProblemSerializer
    permission_classes = (ProblemPermission,)
    filter_backends = [DjangoFilterBackend,
                       filters.OrderingFilter, UnaccentSearchFilter,
                       CanUserModifyFilter]
    filterset_class = ProblemFilterSet
    search_fields = [
        'text', 'series__semester__competition__name', 'series__semester__year', 'order']
    ordering_fields = ['order', 'series__order', 'series__deadline']
    ordering = ['series__deadline', 'order']

    def get_queryset(self):
        queryset = super().get_queryset().filter(
            series__semester__in=Semester.filter_visible(
                Semester.objects.all(), self.request.user)
        ).select_related(
            'series__semester__competition'
        ).prefetch_related('series__semester__competition__permission_group')
        return optimize_problem_queryset(queryset, self.request.user)

    def perform_create(self, serializer):
        """
        Volá sa pri vytvarani objektu,
        checkuju sa tu permissions, ci user vie vytvorit problem v danej sutazi
        """
        series = serializer.validated_data['series']
        if series.can_user_modify(self.request.user):
            serializer.save()
        else:
            raise exceptions.PermissionDenied(
                'Nedostatočné práva na vytvorenie tohoto objektu')

    @action(methods=['get'], detail=True)
    def comments(self, request, pk=None):
        """Vráti komentáre (otázky) k úlohe"""
        comments_objects = self.get_object().get_comments(request.user)
        comments_serialized = map(
            (lambda obj: CommentSerializer(
                obj, context={'request': request}).data),
            comments_objects)
        return Response(comments_serialized, status=status.HTTP_200_OK)

    @action(methods=['post'], detail=True, url_path=r'add-comment',
            permission_classes=[IsAuthenticated])
    def add_comment(self, request, pk=None):
        """Pridá komentár (otázku) k úlohe"""
        problem: Problem = self.get_object()
        also_publish = problem.can_user_modify(request.user)

        problem.add_comment(request.data['text'], request.user, also_publish)
        alert_email = problem.series.semester.competition.alert_email
        send_bulk_html_emails(
            [alert_email],
            'competition/emails/comment_added',
            'Nový komentár',
            {
                'problem': problem.verbose_name(),
                'comment': request.data['text'],
                'user': request.user.profile.get_full_name(),
                'also_publish': also_publish
            }
        )

        if also_publish:
            user_emails = [user.email for user in problem.get_users_in_comment_thread(
            ) if user != request.user]
            send_bulk_html_emails(
                user_emails,
                'competition/emails/comment_added_to_problem',
                'Nový komentár',
                {
                    'problem': problem.verbose_name(),
                    'from_staff': also_publish,
                    'comment': request.data['text'],
                    'user': request.user.profile.get_full_name()
                }
            )

        return Response("Komentár bol pridaný", status=status.HTTP_201_CREATED)

    @action(methods=['get'], detail=True,
            permission_classes=[CompetitionOrganiserPermission])
    def stats(self, request, pk=None):
        """Vráti štatistiky úlohy (histogram, počet riešiteľov...)"""
        return Response(self.get_object().get_stats())

    @action(methods=['post'], detail=True, url_name='upload-solution', url_path='upload-solution')
    def upload_solution(self, request, pk=None):
        """Nahrá užívateľské riešenie k úlohe"""
        problem: Problem = self.get_object()
        if not problem.series.can_submit:
            raise exceptions.ValidationError(
                detail='Túto úlohu už nie je možné odovzdať.')
        event_registration = EventRegistration.get_registration_by_profile_and_event(
            request.user.profile, problem.series.semester)

        if 'file' not in request.FILES:
            raise exceptions.ParseError(detail='Request neobsahoval súbor')

        file = request.FILES['file']

        if file.size > 20971520:  # 20 MB
            raise exceptions.ParseError(
                detail='Riešenie prekročilo maximálnu povolenú veľkosť',
            )

        if mime_type(file) != 'application/pdf':
            raise exceptions.ParseError(
                detail='Riešenie nie je vo formáte pdf')
        late_tag = problem.series.get_actual_late_flag()
        existing_solutions = Solution.objects.filter(
            problem=problem, semester_registration=event_registration)
        if len(existing_solutions) > 0 and late_tag is not None and not late_tag.can_resubmit:
            raise exceptions.ValidationError(
                detail='Túto úlohu už nie je možné odovzdať znova.')
        for solution in existing_solutions:
            solution.solution.delete()
        Solution.objects.filter(
            problem=problem, semester_registration=event_registration).delete()

        solution = Solution.objects.create(
            problem=problem,
            semester_registration=event_registration,
            late_tag=late_tag,
            is_online=True,
            solution=file
        )
        # solution.solution.save(
        #     solution.get_solution_file_name(), file, save=True)

        return Response(status=status.HTTP_201_CREATED)

    @action(methods=['post'], detail=True, url_name='upload-model-solution',
            url_path='upload-model-solution',
            permission_classes=[CompetitionOrganiserPermission])
    def upload_model_solution(self, request, pk=None):
        """Nahrá užívateľské riešenie k úlohe"""
        problem: Problem = self.get_object()
        if 'file' not in request.FILES:
            raise exceptions.ParseError(detail='Request neobsahoval súbor')
        file = request.FILES['file']
        if mime_type(file) != 'application/pdf':
            raise exceptions.ParseError(
                detail='Riešenie nie je vo formáte pdf')
        problem.solution_pdf.save(
            f'vzorak-{problem.pk}.pdf', file, save=True
        )

        return Response(status=status.HTTP_201_CREATED)

    @action(detail=True, url_path='my-solution')
    def my_solution(self, request, pk=None):
        """Vráti riešenie k úlohe pre práve prihláseného užívateľa"""
        problem: Problem = self.get_object()
        event_registration = EventRegistration.get_registration_by_profile_and_event(
            request.user.profile, problem.series.semester)
        solution: Solution = Solution.objects.filter(
            problem=problem, semester_registration=event_registration).latest('uploaded_at')
        file = solution.solution
        if not file:
            raise exceptions.NotFound(
                detail='Zatiaľ nebolo nahraté žiadne riešenie')
        response = FileResponse(file, content_type='application/pdf')
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        response['Pragma'] = 'no-cache'
        response['Expires'] = '0'
        return response

    @action(detail=True, url_path='corrected-solution')
    def corrected_solution(self, request, pk=None):
        """Vráti opravené riešenie k úlohe pre práve prihláseného užívateľa"""
        problem: Problem = self.get_object()
        event_registration = EventRegistration.get_registration_by_profile_and_event(
            request.user.profile, problem.series.semester)
        solution: Solution = Solution.objects.filter(
            problem=problem, semester_registration=event_registration).latest('uploaded_at')
        file = solution.corrected_solution
        if not file:
            raise exceptions.NotFound(
                detail='Toto riešenie ešte nie je opravené')
        response = FileResponse(file, content_type='application/pdf')
        # Cache corrected solutions for 5 minutes.
        # - 'private' = cache only in user's browser, not in shared proxies
        # - 'max-age=300' = cache for 5 minutes (300 seconds)
        # - 'must-revalidate' = always check with server after cache expires
        # Corrected solutions change infrequently (only when admin re-uploads),
        # so short-term caching provides good balance between performance and freshness.
        response['Cache-Control'] = 'private, max-age=300, must-revalidate'
        return response

    @action(methods=['get'], detail=True, permission_classes=[CompetitionOrganiserPermission],
            url_path='download-solutions')
    def download_solutions(self, request, pk=None):
        """Vráti .zip archív všetkých užívateľských riešení k úlohe"""
        solutions = self.get_object().solution_set.all()
        # Open StringIO to grab in-memory ZIP contents
        stream = BytesIO()
        with zipfile.ZipFile(stream, 'w') as zipf:
            for solution in solutions:
                if solution.solution.name:
                    prefix = ''
                    if solution.late_tag is not None:
                        prefix = f'{solution.late_tag.slug}/'
                    file_name = solution.get_solution_file_name()
                    zipf.write(solution.solution.path,
                               f'{prefix}{file_name}')
        response = HttpResponse(stream.getvalue(),
                                content_type="application/x-zip-compressed")

        response['Content-Disposition'] = (
            'attachment; filename=export.zip'
        )

        return response

    @action(methods=['post'], detail=True, permission_classes=[CompetitionOrganiserPermission],
            url_path='upload-corrected')
    def upload_solutions_with_points(self, request, pk=None):
        """Nahrá .zip archív s opravenými riešeniami (pdf-kami)."""
        problem = self.get_object()

        if 'file' not in request.data:
            raise exceptions.ParseError(detail='Žiaden súbor nebol pripojený')

        uploaded_file = request.data['file']

        if not zipfile.is_zipfile(uploaded_file):
            raise exceptions.ParseError(
                detail='Priložený súbor nie je zip')

        try:
            archive = zipfile.ZipFile(uploaded_file)
        except zipfile.BadZipFile as exc:
            raise exceptions.ParseError(
                detail='Súbor zip je poškodený') from exc

        with archive:
            try:
                corrupted_file = archive.testzip()
            except zipfile.BadZipFile as exc:
                raise exceptions.ParseError(
                    detail='Súbor zip je poškodený') from exc
            if corrupted_file is not None:
                raise exceptions.ParseError(
                    detail=f'Súbor zip je poškodený (súbor "{corrupted_file}")')

            corrected, errors, skipped = collect_corrected_solutions(
                archive, problem)

            uploaded: list[CorrectedSolutionFile] = []
            for item in corrected:
                try:
                    _save_corrected_solution(archive, item)
                except CoreValidationError as exc:
                    errors.append(_file_issue(item.filename, ' '.join(exc.messages)))
                    continue
                uploaded.append(item)

        if not uploaded:
            detail = (
                f'Nič sa neuložilo. Počet súborov s chybou: {len(errors)}.' if errors
                else 'V ZIPe sa nenašlo žiadne opravené riešenie. Opravené riešenia musia byť '
                     f'PDF súbory pomenované vo formáte "{CORRECTED_SOLUTION_NAME_FORMAT}".'
            )
            return Response({
                'detail': detail,
                'errors': errors,
                'skipped': skipped,
            }, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'uploaded': [{
                'filename': item.filename,
                'solution_id': item.solution.pk,
                'score': item.score,
            } for item in uploaded],
            'errors': errors,
            'skipped': skipped,
        })


class ProblemAdministrationViewSet(ModelViewSetWithSerializerContext):
    queryset = Problem.objects.all()
    serializer_class = ProblemWithSolutionsSerializer
    permission_classes = (CompetitionOrganiserPermission,)

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.action == 'list':
            # Join namiesto Problem.filter_modifiable: vnorené poddotazy sú pomalé
            queryset = queryset.filter(
                series__semester__competition__in=Competition.filter_modifiable(
                    Competition.objects.all(), self.request.user))
        return queryset.select_related('series', 'correction').prefetch_related(
            'correction__corrected_by__profile',
            'correction__best_solution__semester_registration__profile',
            Prefetch('solution_set', queryset=Solution.objects.select_related(
                'late_tag',
                'semester_registration__profile',
                'semester_registration__school',
                'semester_registration__grade',
                'semester_registration__event__competition',
                'semester_registration__event__semester',
            ).order_by('pk')),
        )

    @action(methods=['post'], detail=True, url_path='upload-points')
    def upload_points(self, request, pk=None):
        problem = self.get_object()
        solutions = request.data['solution_set']
        for solution_dict in solutions:
            solution = Solution.objects.get(pk=solution_dict['id'])
            if solution.problem != problem:
                continue
            solution.score = solution_dict['score']
            try:
                solution.full_clean()
                solution.save()
            except CoreValidationError:
                return Response(status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        return Response(status=status.HTTP_200_OK)


class SeriesViewSet(ModelViewSetWithSerializerContext):
    """
    Obsluhuje API endpoint pre Úlohy
    """
    class SeriesFilterSet(FilterSet):
        competition = Filter(
            field_name='semester__competition')

        class Meta:
            model = Series
            fields = ['order', 'semester']

    queryset = Series.objects.all()
    serializer_class = SeriesWithProblemsSerializer
    permission_classes = (CompetitionRestrictedPermission,)
    http_method_names = ['get', 'head', 'put', 'patch', "post"]
    filter_backends = [
        DjangoFilterBackend,
        UnaccentSearchFilter,
        filters.OrderingFilter,
        CanUserModifyFilter
    ]
    filterset_class = SeriesFilterSet
    search_fields = ['semester__competition__name', 'semester__year']
    ordering_fields = ['deadline']
    ordering = ['-deadline']

    def get_queryset(self):
        return super().get_queryset().filter(
            semester__in=Semester.filter_visible(
                Semester.objects.all(), self.request.user)
        ).select_related(
            'semester__competition'
        ).prefetch_related(
            'semester__late_tags',
            'semester__competition__permission_group',
            Prefetch(
                'problems',
                queryset=optimize_problem_queryset(
                    Problem.objects.all(), self.request.user)
            ),
        )

    def perform_create(self, serializer):
        """
        Vola sa pri vytvarani objektu,
        checkuju sa tu permissions, ci user vie vytvorit semester v danej sutazi
        """
        if Series.can_user_create(self.request.user, serializer.validated_data):
            serializer.save()
        else:
            raise exceptions.PermissionDenied(
                'Nedostatočné práva na vytvorenie tohoto objektu')

    @action(methods=['get'], detail=True)
    def results(self, request: Request, pk: Optional[int] = None):
        """Vráti výsledkovku pre sériu"""
        series = self.get_object()
        if series.frozen_results is not None:
            return Response(json.loads(series.frozen_results), status=status.HTTP_200_OK)
        results = series_results(series)
        return Response(results, status=status.HTTP_200_OK)

    @action(methods=['post'], detail=True, url_path='results/freeze')
    def freeze_results(self, request: Request, pk: Optional[int] = None):
        series: Series = self.get_object()
        try:
            freeze_series_results(series)
        except FreezingNotClosedResults as exc:
            raise exceptions.MethodNotAllowed(
                method='series/results/freeze',
                detail='Séria nemá opravené všetky úlohy a teda sa nedá uzavrieť.') from exc
        except UserHasInvalidSchool as exc:
            raise exceptions.MethodNotAllowed(
                method='series/results/freeze',
                detail=str(exc)) from exc
        try:
            freeze_semester_results(series.semester)
        except FreezingNotClosedResults:
            pass
        return Response('Séria bola uzavretá', status=status.HTTP_200_OK)

    @action(methods=['post'], detail=True, url_path='results/unfreeze')
    def unfreeze_results(self, request: Request, pk: Optional[int] = None):
        series: Series = self.get_object()
        series.unfreeze_results()
        series.semester.unfreeze_results()
        return Response('Séria bola znovu otvorená', status=status.HTTP_200_OK)

    @action(methods=['get'], detail=True)
    def stats(self, request, pk=None):
        """Vráti štatistiky (histogramy, počty riešiteľov) všetkých úloh v sérií"""
        problems = self.get_object().problems.prefetch_related('solution_set')
        stats = []
        for problem in problems:
            stats.append(problem.get_stats())
        return Response(stats, status=status.HTTP_200_OK)

    @action(methods=['get'], detail=False, url_path=r'current/(?P<competition_id>\d+)')
    def current(self, request, competition_id=None):
        """Vráti aktuálnu sériu"""
        semester = Semester.objects.filter(
            competition=competition_id, is_public=True
        ).current()
        if semester is None:
            raise Http404('Súťaž nemá aktuálny semester')
        # get_queryset kvôli prefetchom (inak N+1 dotazy pre úlohy)
        current_semester_series = self.get_queryset().filter(semester=semester)
        current_series = current_semester_series.order_by('deadline')
        current_series = next(
            filter(lambda s: s.can_submit, current_series), None)
        if current_series is None:
            current_series = current_semester_series.order_by(
                '-deadline').first()
        serializer = SeriesWithProblemsSerializer(
            current_series, many=False)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(methods=['get'], detail=False, url_path='sum-methods')
    def sum_methods(self, request, limit=None, offset=None):
        sum_methods = [{'id': sum_method_tuple[0], 'name': sum_method_tuple[1]}
                       for sum_method_tuple in SERIES_SUM_METHODS]
        count = len(sum_methods)

        limit = request.query_params.get(
            'limit', None)
        offset = request.query_params.get(
            'offset', None)

        if limit is None and offset is None:
            return Response(
                sum_methods,
                status=status.HTTP_200_OK
            )
        try:
            limit = 20 if limit is None else int(limit)
            offset = 0 if offset is None else int(offset)
        except ValueError:
            return Response(
                {"detail": "Invalid limit or offset"},
                status=status.HTTP_400_BAD_REQUEST
            )
        url = self.request.build_absolute_uri()
        return Response(
            {
                "count": count,
                "next": replace_query_param(
                    url, 'offset', min(offset+limit, count)
                ) if min(offset+limit, count) != offset else None,
                "previous": replace_query_param(
                    url, 'offset', max(0, offset-limit)
                ) if max(offset-limit, 0) != offset else None,
                "results": sum_methods[min(offset, count):min(offset+limit, count)]
            }
        )


class SolutionViewSet(viewsets.ModelViewSet):
    """Užívateľské riešenia"""
    class SolutionFilterSet(FilterSet):
        profile = Filter(
            field_name='semester_registration__profile'
        )
        school = profile = Filter(
            field_name='semester_registration__school'
        )
        missing_file = BooleanFilter(
            'solution', lookup_expr='isnull'
        )
        missing_corrected_file = BooleanFilter(
            'corrected_solution', lookup_expr='isnull'
        )
        uploaded_after = Filter(
            'uploaded_at', lookup_expr='gt'
        )
        uploaded_before = Filter(
            'uploaded_at', lookup_expr='lt'
        )
        series = Filter('problem__series')
        order = Filter('problem__order')
        semester = Filter('problem__series__semester')
        competition = Filter('problem__series__semester__competition')

        class Meta:
            model = Solution
            fields = ['problem', 'late_tag', 'semester_registration']
    queryset = Solution.objects.all()
    serializer_class = SolutionSerializer
    filter_backends = [DjangoFilterBackend,
                       UnaccentSearchFilter, filters.OrderingFilter,
                       CanUserModifyFilter]
    filterset_class = SolutionFilterSet
    search_fields = ['semester_registration__profile__first_name',
                     'semester_registration__profile__last_name']
    ordering_fields = ['problem', 'score', 'uploaded_at']
    ordering = ['uploaded_at']
    # Participants reach their own solutions through ProblemViewSet
    # (upload-solution, my-solution, corrected-solution); this listing
    # exposes every participant's name and score.
    permission_classes = (CompetitionOrganiserPermission,)

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.action == 'list':
            # Join namiesto Solution.filter_modifiable: vnorené poddotazy sú pomalé
            queryset = queryset.filter(
                problem__series__semester__competition__in=Competition.filter_modifiable(
                    Competition.objects.all(), self.request.user))
        return queryset

    def perform_create(self, serializer):
        self._check_can_modify_targets(serializer.validated_data)
        serializer.save()

    def perform_update(self, serializer):
        self._check_can_modify_targets(serializer.validated_data)
        serializer.save()

    def _check_can_modify_targets(self, validated_data):
        """Riešenie nemožno vytvoriť ani presunúť do cudzej súťaže"""
        for field in ('problem', 'semester_registration'):
            target = validated_data.get(field)
            if target is not None and not target.can_user_modify(self.request.user):
                raise exceptions.PermissionDenied(
                    'Nedostatočné práva na úpravu tohoto objektu')

    @action(methods=['post'], detail=True, url_path='add-positive-vote',
            permission_classes=[CompetitionOrganiserPermission])
    def add_positive_vote(self, request, pk=None):
        """Pridá riešeniu kladný hlas"""
        self.get_object().set_vote(Vote.POSITIVE)
        return Response('Pridaný pozitívny hlas.', status=status.HTTP_200_OK)

    @action(methods=['post'], detail=True, url_path='add-negative-vote',
            permission_classes=[CompetitionOrganiserPermission])
    def add_negative_vote(self, request, pk=None):
        """Pridá riešeniu negatívny hlas"""
        self.get_object().set_vote(Vote.NEGATIVE)
        return Response('Pridaný negatívny hlas.', status=status.HTTP_200_OK)

    @action(methods=['post'], detail=True, url_path='remove-vote',
            permission_classes=[CompetitionOrganiserPermission])
    def remove_vote(self, request, pk=None):
        """Odoberie riešeniu hlas"""
        self.get_object().set_vote(Vote.NONE)
        return Response('Hlas Odobraný.', status=status.HTTP_200_OK)

    @action(methods=['get'], detail=True, url_path='file-solution',
            permission_classes=[ProblemPermission])
    def file_solution(self, request, pk=None):
        """Stiahne riešenie"""
        solution = self.get_object()
        file = solution.solution
        if not file:
            raise exceptions.NotFound(
                detail='Zatiaľ nebolo nahraté žiadne riešenie')
        return FileResponse(
            file, content_type='application/pdf',
        )

    @action(methods=['get'], detail=True, url_path='file-corrected',
            permission_classes=[ProblemPermission])
    def file_corrected(self, request, pk=None):
        """Stiahne opravenú verziu riešenia"""
        solution = self.get_object()
        file = solution.corrected_solution
        if not file:
            raise exceptions.NotFound(
                detail='Zatiaľ nebolo nahraté žiadne riešenie')
        return FileResponse(
            file, content_type='application/pdf',
        )

    @action(methods=['post'], detail=True,
            url_path='upload-solution-file',
            permission_classes=[ProblemPermission])
    def upload_solution_file(self, request, pk=None):
        solution: Solution = self.get_object()
        if 'file' not in request.FILES:
            raise exceptions.ParseError(detail='Request neobsahoval súbor')

        file = request.FILES['file']
        if mime_type(file) != 'application/pdf':
            raise exceptions.ParseError(
                detail='Riešenie nie je vo formáte pdf')
        solution.solution.save(
            solution.get_solution_file_path(), file, save=True
        )
        return Response(status=status.HTTP_201_CREATED)

    @action(methods=['post'], detail=True,
            url_path='upload-corrected-solution-file',
            permission_classes=[ProblemPermission])
    def upload_corrected_solution_file(self, request, pk=None):
        solution: Solution = self.get_object()
        if 'file' not in request.FILES:
            raise exceptions.ParseError(detail='Request neobsahoval súbor')

        file = request.FILES['file']
        if mime_type(file) != 'application/pdf':
            raise exceptions.ParseError(
                detail='Riešenie nie je vo formáte pdf')
        if file.name:
            try:
                points, _, file_solution = parse_corrected_solution_file_name(
                    file.name)
                if file_solution == solution:
                    solution.score = points
                    solution.save()
            except CoreValidationError:
                pass
        solution.corrected_solution.save(
            solution.get_corrected_solution_file_path(), file, save=True
        )
        return Response(status=status.HTTP_201_CREATED)


class SemesterListViewSet(viewsets.ReadOnlyModelViewSet):
    """Zoznam zverejnených semestrov (iba základné informácie)"""
    queryset = Semester.objects.filter(
        is_public=True).prefetch_related('series_set', 'late_tags')
    serializer_class = SemesterSerializer
    permission_classes = (CompetitionRestrictedPermission,)
    filter_backends = [DjangoFilterBackend,
                       UnaccentSearchFilter, filters.OrderingFilter,
                       CanUserModifyFilter]
    http_method_names = ['get', 'post', 'head']
    filterset_fields = ['competition']
    ordering = ['-start']
    search_fields = ['competition__name', 'year']
    ordering_fields = ['start', 'end', 'year']


class SemesterViewSet(ModelViewSetWithSerializerContext):
    """Semestre - aj so sériami a problémami"""
    queryset = Semester.objects.all()
    serializer_class = SemesterWithProblemsSerializer
    permission_classes = (CompetitionRestrictedPermission,)
    filter_backends = [DjangoFilterBackend,
                       UnaccentSearchFilter, filters.OrderingFilter,
                       CanUserModifyFilter]
    filterset_fields = ['school_year',
                        'season_code', 'competition']
    search_fields = ['competition__name', 'year', 'school_year']
    ordering_fields = ['start', 'end', 'year']
    ordering = ['-start']
    http_method_names = ['get', 'head', 'put', 'patch', 'post']

    def get_queryset(self):
        queryset = Semester.filter_visible(
            super().get_queryset(), self.request.user)
        # Ostatné akcie (výsledky, školy, účastníci) SemesterWithProblemsSerializer
        # nepoužívajú, prefetch by im len pridal dotazy
        if self.action not in ('list', 'retrieve', 'current'):
            return queryset
        # Prefetchnuté série dostanú tento semester ako .semester, takže late_tags
        # a permission_group stačí načítať tu, nie pre každú sériu
        return queryset.select_related('competition').prefetch_related(
            'late_tags',
            'competition__permission_group',
            'publication_set',
            Prefetch(
                'series_set',
                queryset=Series.objects.prefetch_related(Prefetch(
                    'problems',
                    queryset=optimize_problem_queryset(
                        Problem.objects.all(), self.request.user)
                ))
            ),
        )

    def perform_create(self, serializer):
        """
        Vola sa pri vytvarani objektu,
        checkuju sa tu permissions, ci user vie vytvorit semester v danej sutazi
        """
        competition = serializer.validated_data['competition']
        if competition.can_user_modify(self.request.user):
            serializer.save()
        else:
            raise exceptions.PermissionDenied(
                'Nedostatočné práva na vytvorenie tohoto objektu')

    @action(methods=['post'], detail=True, url_path='results/freeze')
    def freeze_results(self, request: Request, pk: Optional[int] = None):
        semester: Semester = self.get_object()
        try:
            freeze_semester_results(semester)
        except FreezingNotClosedResults as exc:
            raise exceptions.MethodNotAllowed(
                method='series/results/freeze',
                detail='Semester nemá uzavreté všetky série a teda sa nedá uzavrieť.') from exc
        return Response('Semester bol uzavretý', status=status.HTTP_200_OK)

    @action(methods=['post'], detail=True, url_path='results/unfreeze')
    def unfreeze_results(self, request: Request, pk: Optional[int] = None):
        semester: Semester = self.get_object()
        semester.unfreeze_results()
        return Response('Semester bol znova otvorený', status=status.HTTP_200_OK)

    @action(methods=['get'], detail=True)
    def results(self, request, pk=None):
        """Vráti výsledkovku semestra"""
        semester = self.get_object()
        current_results = semester_results(semester)
        return Response(current_results, status=status.HTTP_200_OK)

    @action(methods=['get'], detail=True,
            permission_classes=[CompetitionOrganiserPermission])
    def schools(self, request, pk=None):
        """Vráti školy, ktorých žiaci boli zapojený do semestra"""
        semester = self.get_object()
        schools = School.objects.filter(eventregistration__event=semester)\
            .distinct()\
            .order_by('city', 'street')
        serializer = SchoolSerializer(schools, many=True)
        return Response(serializer.data)

    @action(methods=['get'], detail=True,
            url_path='offline-schools', permission_classes=[CompetitionOrganiserPermission])
    def offline_schools(self, request, pk=None):
        """Vráti školy, ktorých aspoň nejaký žiaci odovzdali papierové riešenia"""
        semester = self.get_object()
        schools = School.objects.filter(eventregistration__event=semester)\
            .filter(eventregistration__solution__is_online=False)\
            .distinct()\
            .order_by('city', 'street')
        serializer = SchoolSerializer(schools, many=True)
        return Response(serializer.data)

    @action(methods=['get'], detail=True,
            url_path=r'invitations/(?P<num_participants>\d+)/(?P<num_substitutes>\d+)',
            permission_classes=[CompetitionOrganiserPermission])
    def invitations(self, request, pk=None, num_participants=32, num_substitutes=20):
        """Vráti TeXovský kus zdrojáku pre výrobu pozvánky na sústredenie pre účastníka"""
        semester = self.get_object()
        num_participants = int(num_participants)
        num_substitutes = int(num_substitutes)
        participants = generate_praticipant_invitations(
            semester_results(semester),
            num_participants,
            num_substitutes
        )
        participants.sort(key=itemgetter('first_name'))
        participants.sort(key=itemgetter('last_name'))

        return Response(participants, status=status.HTTP_200_OK)

    @action(methods=['get'], detail=True,
            url_path=r'school-invitations/(?P<num_participants>\d+)/(?P<num_substitutes>\d+)',
            permission_classes=[CompetitionOrganiserPermission])
    def school_invitations(self, request, pk=None, num_participants=32, num_substitutes=20):
        """Vráti TeXovský kus zdrojáku pre výrobu pozvánky na sústredenie pre školu"""
        num_participants = int(num_participants)
        num_substitutes = int(num_substitutes)
        semester = self.get_object()
        participants = generate_praticipant_invitations(
            semester_results(semester),
            num_participants,
            num_substitutes
        )
        participants.sort(key=itemgetter('first_name'))
        participants.sort(key=itemgetter('last_name'))
        participants.sort(key=lambda p: p['school']['code'])
        last_school = None
        schools = []
        for participant in participants:
            if last_school != participant['school']:
                last_school = participant['school']
                schools.append(
                    {'school_name': last_school, 'participants': []})
            schools[-1]['participants'].append(participant)

        return Response(schools, status=status.HTTP_200_OK)

    @action(methods=['get'], detail=False, url_path=r'current/(?P<competition_id>\d+)')
    def current(self, request, competition_id=None):
        """Vráti aktuálny semester"""
        current_semester = self.get_queryset().filter(
            competition=competition_id, is_public=True).current()
        serializer = SemesterWithProblemsSerializer(
            current_semester, many=False)
        return Response(serializer.data)

    @action(methods=['get'], detail=False, url_path=r'current-results/(?P<competition_id>\d+)')
    def current_results(self, request, competition_id=None):
        """Vráti výsledky pre aktuálny semester"""
        current_semester = self.get_queryset().filter(
            competition=competition_id, is_public=True).current()
        current_results = semester_results(current_semester)
        return Response(current_results, status=status.HTTP_201_CREATED)

    def __get_participants(self):
        semester = self.get_object()
        participants_id = []

        for series in semester.series_set.all():
            solutions = Solution.objects.only('semester_registration')\
                .filter(problem__series=series)\
                .order_by('semester_registration')

            for solution in solutions:
                participants_id.append(
                    solution.semester_registration.profile.pk)

        profiles = Profile.objects.only("user").filter(pk__in=participants_id)
        serializer = ProfileExportSerializer(profiles, many=True)
        return serializer

    @action(methods=['get'], detail=True,
            permission_classes=[CompetitionOrganiserPermission])
    def participants(self, request, pk=None):
        """Vráti všetkých užívateľov zapojených do semestra"""
        serializer = self.__get_participants()
        return Response(serializer.data)

    @action(methods=['get'], detail=True, url_path='participants-export',
            permission_classes=[CompetitionOrganiserPermission])
    def participants_export(self, request, pk=None):
        """Vráti všetkých užívateľov zapojených do semestra"""
        semester = self.get_object()
        ordered_profile_ids = [
            row['registration']['profile']['id']
            for row in semester_results(semester)
        ]
        profiles = Profile.objects.only(
            'user').filter(pk__in=ordered_profile_ids)
        profiles_by_id = {profile.pk: profile for profile in profiles}
        ordered_profiles = [
            profiles_by_id[profile_id]
            for profile_id in ordered_profile_ids
            if profile_id in profiles_by_id
        ]
        serializer = ProfileExportSerializer(ordered_profiles, many=True)
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="export.csv"'
        header = ProfileExportSerializer.Meta.fields
        writer = csv.DictWriter(response, fieldnames=header)
        writer.writeheader()
        writer.writerows(serializer.data)
        return response

    def post(self, request, format_post):
        """Založí nový semester"""
        serializer = SemesterSerializer(data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class EventViewSet(ModelViewSetWithSerializerContext):
    """Ročníky akcií (napríklad Matboj 2021)"""
    class EventFilterSet(FilterSet):

        class SuitableForGradeFilter(ModelChoiceFilter):
            def filter(self, qs: BaseManager, value: Grade):
                if value is None:
                    return qs
                return qs.filter(
                    competition__min_years_until_graduation__lte=value.years_until_graduation
                )

        grade = SuitableForGradeFilter(queryset=Grade.objects.all())
        future = UpcomingFilter(field_name='end')
        competition_type = ModelChoiceFilter(
            field_name='competition__competition_type',
            queryset=CompetitionType.objects.all()
        )
        competition_type_exclude = ModelChoiceFilter(
            field_name='competition__competition_type',
            queryset=CompetitionType.objects.all(),
            exclude=True
        )

        class Meta:
            model = Event
            fields = ['school_year',
                      'season_code', 'location', 'competition']

    queryset = Event.objects.all()
    serializer_class = EventSerializer
    permission_classes = (CompetitionRestrictedPermission,)
    filter_backends = [DjangoFilterBackend,
                       UnaccentSearchFilter, filters.OrderingFilter,
                       CanUserModifyFilter]
    filterset_class = EventFilterSet
    search_fields = ['competition__name', 'year', 'additional_name']
    ordering_fields = ['start', 'end', 'year']
    ordering = ['-start']

    def get_queryset(self):
        return optimize_event_queryset(super().get_queryset())

    def perform_create(self, serializer):
        """
        Vola sa pri vytvarani objektu,
        checkuju sa tu permissions, ci user vie vytvorit event v danej sutazi
        """
        if Event.can_user_create(self.request.user, serializer.validated_data):
            serializer.save()
        else:
            raise exceptions.PermissionDenied(
                'Nedostatočné práva na vytvorenie tohoto objektu')

    @action(methods=['post'], detail=True, permission_classes=[IsAuthenticated])
    def register(self, request, pk=None):
        """Registruje prihláseného užívateľa na akciu"""
        event: Event = self.get_object()
        profile = request.user.profile
        if not event.is_active:
            raise ValidationError('Súťaž aktuálne neprebieha.')
        if not event.can_user_participate(request.user):
            raise ValidationError(
                'Používateľa nie je možné registrovať - Zlá veková kategória')
        if EventRegistration.get_registration_by_profile_and_event(
                profile, event):
            raise ValidationError('Používateľ je už zaregistrovaný')
        EventRegistration.objects.create(
            event=event,
            school=profile.school,
            profile=profile,
            grade=Grade.get_grade_by_year_of_graduation(
                profile.year_of_graduation),
        )

        return Response(status=status.HTTP_201_CREATED)

    @action(
        methods=['get'],
        detail=True,
        permission_classes=[IsAuthenticated],
        url_path='can-participate'
    )
    def can_participate(self, request, pk=None):
        event = self.get_object()
        return Response(
            {'can-participate': event.can_user_participate(request.user)},
            status=status.HTTP_200_OK
        )

    @action(methods=['get'], detail=True, permission_classes=[IsAuthenticated])
    def participants(self, request, pk=None):
        event = self.get_object()
        # Profile serializer
        return event.registered_profiles()

    @action(methods=['get'], detail=False, permission_classes=[IsAuthenticated])
    def active(self, request):
        """Get all active events"""
        active_events = self.get_queryset().active()
        serializer = self.serializer_class(active_events, many=True)
        return Response(serializer.data)


class EventRegistrationViewSet(viewsets.ModelViewSet):
    """Registrácie na akcie"""

    class EventRegistrationFilterSet(FilterSet):

        class SuitableForProblemFilter(ModelChoiceFilter):
            def filter(self, qs: BaseManager, value: Problem):
                if value is None:
                    return qs

                return qs.filter(
                    event=value.series.semester
                )

        problem = SuitableForProblemFilter(queryset=Problem.objects.all())
        future = UpcomingFilter(field_name='end')

        class Meta:
            model = EventRegistration
            fields = ['school',
                      'profile', 'grade', 'event']

    queryset = EventRegistration.objects.select_related(
        'profile', 'school', 'grade', 'event__competition', 'event__semester')
    filter_backends = [DjangoFilterBackend,
                       UnaccentSearchFilter, filters.OrderingFilter,
                       CanUserModifyFilter]
    filterset_class = EventRegistrationFilterSet
    search_fields = ['profile__first_name', 'profile__last_name']
    ordering_fields = ['event__start']
    ordering = ['event__start']
    permission_classes = (EventRegistrationPermission,)

    def get_serializer_class(self):
        if self.action in ['list', 'retrieve', 'my']:
            return EventRegistrationReadSerializer
        return EventRegistrationWriteSerializer

    @action(methods=['get'], detail=False, permission_classes=[IsAuthenticated])
    def my(self, request):
        """Registrácie prihláseného používateľa, bez stránkovania"""
        # Filter cez profile__user namiesto request.user.profile: používateľ
        # bez profilu dostane prázdny zoznam a nie výnimku
        registrations = self.get_queryset().filter(
            profile__user=request.user).order_by('event__start', 'pk')
        return Response(self.get_serializer(registrations, many=True).data)

    def perform_create(self, serializer):
        if not EventRegistration.can_user_create(self.request.user, serializer.validated_data):
            raise exceptions.PermissionDenied(
                'Nedostatočné práva na vytvorenie tohoto objektu')

        return super().perform_create(serializer)


class PublicationTypeViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = PublicationType.objects.all()
    serializer_class = PublicationTypeSerializer


class PublicationViewSet(viewsets.ModelViewSet):
    """Publikácie(výsledky, brožúrky, časopisy, ...)"""
    queryset = Publication.objects.select_related('event__competition', 'event__semester')
    serializer_class = PublicationSerializer
    permission_classes = (CompetitionRestrictedPermission,)
    filter_backends = [DjangoFilterBackend,
                       UnaccentSearchFilter, filters.OrderingFilter,
                       CanUserModifyFilter]
    filterset_fields = ['publication_type',
                        'event', 'order']
    search_fields = ['name', 'order', 'publication_type']
    ordering_fields = ['name', 'order', 'publication_type']

    def perform_create(self, serializer):
        '''
        Vola sa pri vytvarani objektu,
        checkuju sa tu permissions, ci user vie vytvorit publication v danom evente
        '''
        self._ensure_file_attached(serializer)

        if Publication.can_user_create(self.request.user, serializer.validated_data):
            serializer.save()
        else:
            raise exceptions.PermissionDenied(
                'Nedostatočné práva na vytvorenie tohoto objektu')

    def perform_update(self, serializer):
        if not serializer.partial:
            self._ensure_file_attached(serializer)

        return super().perform_update(serializer)

    @staticmethod
    def _ensure_file_attached(serializer: PublicationSerializer):
        if 'file' not in serializer.validated_data:
            raise exceptions.ValidationError(
                'Publikácia musí mať pripojený súbor'
            )


class GradeViewSet(viewsets.ReadOnlyModelViewSet):
    """Ročníky riešiteľov (Z9,S1 ...)"""
    queryset = Grade.objects.filter(is_active=True).all()
    serializer_class = GradeSerializer


class LateTagViewSet(viewsets.ReadOnlyModelViewSet):
    """Omeškania"""
    queryset = LateTag.objects.all()
    serializer_class = LateTagSerializer


class CampViewSet(viewsets.ModelViewSet):
    """Sústredenia"""
    class CampFilterSet(FilterSet):
        competition = ModelChoiceFilter(
            field_name='event__competition',
            queryset=Competition.objects.all()
        )
        competition_type = ModelChoiceFilter(
            field_name='event__competition__competition_type',
            queryset=CompetitionType.objects.all()
        )
        school_year = CharFilter(field_name='event__school_year')

        class Meta:
            model = Camp
            fields = ['event']

    queryset = Camp.objects.select_related(
        'event__competition').prefetch_related('links')
    serializer_class = CampSerializer
    permission_classes = (CompetitionRestrictedPermission,)
    filter_backends = [DjangoFilterBackend,
                       UnaccentSearchFilter, filters.OrderingFilter]
    filterset_class = CampFilterSet
    search_fields = ['additional_name', 'location',
                     'leaders', 'story', 'description']
    # Bez view-level `ordering`, aby sa použilo Camp.Meta.ordering
    # (NULLS LAST pre neznámy začiatok a tiebreaker podľa pk)
    ordering_fields = ['start', 'end']

    def perform_create(self, serializer):
        """
        Vola sa pri vytvarani objektu,
        checkuju sa tu permissions, ci user vie vytvorit sustredenie v danom evente
        """
        if Camp.can_user_create(self.request.user, serializer.validated_data):
            serializer.save()
        else:
            raise exceptions.PermissionDenied(
                'Nedostatočné práva na vytvorenie tohoto objektu')

    def perform_update(self, serializer):
        if 'event' in serializer.validated_data and not Camp.can_user_create(
                self.request.user, serializer.validated_data):
            raise exceptions.PermissionDenied(
                'Nedostatočné práva na presunutie sústredenia do tohto eventu')
        serializer.save()
