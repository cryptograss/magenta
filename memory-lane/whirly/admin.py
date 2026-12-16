from django.contrib import admin

from .models import EPK, Access, Contact, Note, Pitch, Scene, Show, Venue


class NoteInline(admin.TabularInline):
    model = Note
    extra = 0
    fields = ['kind', 'body', 'written_by', 'happened_at']


class PitchInline(admin.TabularInline):
    model = Pitch
    extra = 0


@admin.register(Scene)
class SceneAdmin(admin.ModelAdmin):
    list_display = ['name', 'wanted', 'wiki_title']
    list_filter = ['wanted']
    search_fields = ['name', 'wiki_title']


@admin.register(Venue)
class VenueAdmin(admin.ModelAdmin):
    list_display = ['name', 'scene', 'wiki_title']
    list_filter = ['scene']
    search_fields = ['name', 'wiki_title']


@admin.register(Contact)
class ContactAdmin(admin.ModelAdmin):
    list_display = ['name', 'role', 'organization', 'email', 'phone']
    search_fields = ['name', 'organization', 'email', 'phone']
    filter_horizontal = ['venues', 'scenes']


@admin.register(Show)
class ShowAdmin(admin.ModelAdmin):
    list_display = ['__str__', 'status', 'date', 'venue', 'scene', 'contact']
    list_filter = ['status', 'scene']
    search_fields = ['venue__name', 'scene__name', 'notes']
    inlines = [PitchInline, NoteInline]


admin.site.register(EPK)
admin.site.register(Note)


@admin.register(Access)
class AccessAdmin(admin.ModelAdmin):
    list_display = ['name', 'allowed', 'by', 'note', 'created_at']
