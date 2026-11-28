from django.contrib import admin, messages
from django.http import HttpResponseRedirect

from competition.models import (Camp, CampLink, Comment, Competition, Event,
                                EventRegistration,
                                Grade, LateTag, Problem, ProblemCorrection,
                                Publication, PublicationType, RegistrationLink,
                                Semester, Series, Solution)


@admin.register(Grade)
class GradeAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'tag',
        'years_until_graduation',
        'is_active'
    )


@admin.register(Competition)
class CompetitionAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'start_year',
        'competition_type'
    )


@admin.register(Series)
class SeriesAdmin(admin.ModelAdmin):
    list_display = (
        '__str__',
        'competition',
        'semester',
        'order',
        'deadline',
        'active',
        'complete',
    )

    list_filter = (
        'semester__competition',
    )

    search_fields = (
        'semester__year',
        'semester__competition__name',
        'semester__school_year',
        'semester__season_code'
    )

    @staticmethod
    def complete(obj: Series):
        return obj.complete
    complete.boolean = True
    complete.admin_order_field = 'complete'

    @staticmethod
    def active(obj: Series):
        return not obj.is_past_deadline
    active.boolean = True

    @staticmethod
    def competition(obj: Series):
        return obj.semester.competition
    competition.admin_order_field = 'semester__competition'


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    list_display = (
        '__str__',
        'competition',
        'year',
        'school_year',
        'start',
        'end',
    )

    list_filter = (
        'competition',
        'school_year'
    )

    search_fields = (
        'year',
        'competition__name',
        'school_year',
    )


@admin.register(Semester)
class SemesterAdmin(admin.ModelAdmin):
    list_display = (
        '__str__',
        'competition',
        'year',
        'school_year',
        'season_code',
        'start',
        'end',
        'is_public',
    )

    list_filter = (
        'competition',
        'school_year',
        'season_code',
        'is_public',
    )

    search_fields = (
        'year',
        'competition__name',
        'school_year',
        'season_code'
    )


@admin.register(Problem)
class ProblemAdmin(admin.ModelAdmin):
    list_display = (
        '__str__',
        'order',
        'series',
        'get_text',
    )

    search_fields = (
        'text',
    )

    @staticmethod
    def get_text(obj):
        return obj.text[:70] + '...'


@admin.register(Solution)
class SolutionAdmin(admin.ModelAdmin):
    list_display = (
        'solution_name',
        'problem',
        'semester_registration',
        'uploaded_at',
        'late_tag',
        'is_online',
        'score',
    )

    list_editable = ('score', )

    list_filter = (
        'semester_registration__event__competition',
        'late_tag',
        'is_online',
        'score',
    )
    search_fields = (
        'semester_registration__profile__first_name',
        'semester_registration__profile__last_name',
        'semester_registration__profile__user__email',
    )

    date_hierarchy = 'uploaded_at'

    @staticmethod
    def solution_name(obj):
        return obj.semester_registration.profile.get_full_name()\
            + ' | ' + str(obj.problem.order)


@admin.register(PublicationType)
class PublicationTypeAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'code',
    )


@admin.register(Publication)
class PublicationAdmin(admin.ModelAdmin):
    change_form_template = 'competition/admin/publication_change.html'

    def response_change(self, request, obj):
        if 'generate-name' in request.POST:
            obj.generate_name(forced=True)

            if obj.name:
                self.message_user(request, 'Meno bolo vygenerované')
            else:
                self.message_user(
                    request, 'Meno sa nepodarilo vygenerovať', level=messages.ERROR)

            return HttpResponseRedirect('.')

        return super().response_change(request, obj)


@admin.register(Comment)
class CommentAdmin(admin.ModelAdmin):
    list_display = (
        '__str__',
        'problem',
        'text',
        'posted_at',
        'posted_by',
        'state',
        'hidden_response'
    )

    list_filter = (
        'posted_by',
        'problem',
        'state',
    )
    search_fields = (
        'text',
        'posted_by__email',
        'posted_by__profile__first_name',
        'posted_by__profile__last_name',
    )


@admin.register(EventRegistration)
class EventRegistrationAdmin(admin.ModelAdmin):
    list_display = (
        # '__str__',
        'profile',
        'school',
        'grade',
        'event',
    )

    list_filter = (
        'profile',
        'school',
        'grade',
        'event',
    )

    ordering = (
        'event',
    )

    search_fields = (
        'profile__first_name',
        'profile__last_name',
        'profile__user__email',
    )


@admin.register(RegistrationLink)
class RegistrationLinkAdmin(admin.ModelAdmin):
    list_display = (
        'event',
        'start',
        'end'
    )

    search_fields = (
        'event__year',
        'event__competition__name',
        'event__school_year'
    )


@admin.register(ProblemCorrection)
class ProblemCorrectionAdmin(admin.ModelAdmin):
    list_display = (
        'problem',
    )

    list_filter = (
        'problem',
    )


@admin.register(LateTag)
class LateTagAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'upper_bound'
    )


class CampLinkInline(admin.TabularInline):
    model = CampLink
    extra = 1
    fields = ('title', 'url', 'order')


@admin.register(Camp)
class CampAdmin(admin.ModelAdmin):
    inlines = (CampLinkInline,)
    autocomplete_fields = ('event',)
    list_display = (
        '__str__',
        'event',
        'display_date',
        'location',
    )
    list_filter = (
        'event__competition',
    )
    search_fields = (
        'additional_name',
        'location',
        'leaders',
        'event__competition__name',
        'event__school_year',
    )
    date_hierarchy = 'start'
    fieldsets = (
        (None, {
            'fields': ('event', 'additional_name'),
        }),
        ('Termín a miesto', {
            'fields': (('start', 'end'), 'date_text', 'location'),
            'description': 'Ak nepoznáme presný termín, vyplň textový termín '
                           '(zobrazí sa namiesto dátumov). Približný začiatok '
                           'pomôže správne zoradiť sústredenia.',
        }),
        ('Obsah', {
            'fields': ('leaders', 'story', 'description'),
        }),
    )

    @admin.display(description='termín', ordering='start')
    def display_date(self, obj: Camp):
        return obj.display_date
