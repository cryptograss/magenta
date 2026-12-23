from django.urls import path

from . import views

app_name = 'whirly'

urlpatterns = [
    path('', views.front, name='front'),
    path('read/<int:pk>/', views.intake, name='intake'),
    path('settings/', views.settings_page, name='settings'),
    path('calendar/', views.calendar, name='calendar'),
    path('board/', views.board, name='board'),
    path('appointments/new/', views.appointment_add, name='appointment_add'),
    path('appointments/<int:pk>/', views.appointment, name='appointment'),
    path('columns/', views.columns, name='columns'),
    path('cell/', views.cell, name='cell'),
    path('shows/new/', views.show_add, name='show_add'),
    path('shows/<int:pk>/', views.show, name='show'),
    path('contacts/', views.contacts, name='contacts'),
    path('contacts/<int:pk>/', views.contact, name='contact'),
    path('media/', views.media, name='media'),
    path('media/<int:pk>/', views.media_item, name='media_item'),
    path('press/', views.press, name='press'),
    path('press/<int:pk>/', views.press_release, name='press_release'),
    path('pr/<str:token>/', views.press_public, name='press_public'),
    path('press/<int:pk>/img/<int:n>/', views.press_image, name='press_image'),
    path('press/<int:pk>/img/<int:n>/full/', views.press_image, {'which': 'full'}, name='press_image_full'),
    path('pr/<str:token>/img/<int:n>/', views.press_public_image, name='press_public_image'),
    path('pr/<str:token>/img/<int:n>/full/', views.press_public_image, {'which': 'full'}, name='press_public_image_full'),
    path('import/', views.import_sheet, name='import'),
    path('people/', views.people, name='people'),
    path('scenes/', views.scenes, name='scenes'),
    path('epks/', views.epks, name='epks'),
    path('public/', views.public, name='public'),
    path('mail/', views.mailbox, name='mail'),
    path('mail/<int:pk>/', views.mail_item, name='mail_item'),
    path('mail/<int:pk>/file/<int:n>/', views.mail_file, name='mail_file'),
    path('texts/', views.texts_page, name='texts'),
    path('texts/hook/', views.texts_hook, name='texts_hook'),
    path('texts/file/<int:pk>/', views.text_file, name='text_file'),
    path('texts/with/<str:number>/', views.text_thread, name='text_thread'),
    path('texting/', views.texting, name='texting'),
    path('texting/privacy/', views.texting, {'which': 'privacy'}, name='texting_privacy'),
]
