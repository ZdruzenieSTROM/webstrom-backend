from django.contrib import admin

from personal.models import OtherSchoolRequest, Profile, School


@admin.register(School)
class SchoolAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'street',
        'city',
        'abbreviation',
    )
    search_fields = (
        'name',
        'street',
        'city',
        'abbreviation'
    )


@admin.register(OtherSchoolRequest)
class OtherSchoolRequestAdmin(admin.ModelAdmin):
    list_display = (
        'profile',
        'school_info'
    )


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = (
        'first_name',
        'last_name',
        'user',
        'school',
        'year_of_graduation'
    )
    search_fields = (
        'first_name',
        'last_name',
        'user__email'
    )
    raw_id_fields = ('user', 'school')

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser
