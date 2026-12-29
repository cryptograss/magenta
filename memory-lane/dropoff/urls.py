from django.urls import path

from . import views

app_name = 'dropoff'
urlpatterns = [
    path('', views.front, name='front'),
    path('move/', views.move, name='move'),
    path('leave/', views.leave_ticked, name='leave-ticked'),
    path('laptop/key/', views.laptop_key, name='laptop-key'),
    path('laptop/waiting/', views.waiting, name='waiting'),
    path('laptop/<uuid:pk>/ticket/', views.ticket, name='ticket'),
    path('laptop/<uuid:pk>/here/', views.here, name='here'),
    path('laptop/<uuid:pk>/found/', views.found, name='found'),
    path('laptop/<uuid:pk>/trouble/', views.trouble, name='trouble'),
    path('<uuid:pk>/file/', views.file, name='file'),
    path('<uuid:pk>/leave/', views.leave, name='leave'),
    path('<uuid:pk>/again/', views.again, name='again'),
]
