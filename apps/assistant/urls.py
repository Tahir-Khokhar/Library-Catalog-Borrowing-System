from django.urls import path

from apps.assistant import views

app_name = "assistant"

urlpatterns = [
    path("", views.chat_page, name="chat"),
    path("api/", views.chat_api, name="chat-api"),
    path("clear/", views.chat_clear, name="chat-clear"),
]
