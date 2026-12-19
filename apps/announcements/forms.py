
"""Forms for class announcements."""

import uuid

from django import forms

from apps.announcements.models import (
    CALENDAR_TAGS,
    Announcement,
    AnnouncementTag,
)
from apps.channels.models import Channel, ChannelType


class AnnouncementForm(forms.ModelForm):
    """Unified form for publishing announcements."""

    submission_id = forms.UUIDField(
        widget=forms.HiddenInput,
        initial=uuid.uuid4,
    )

    subject_channel = forms.ModelChoiceField(
        queryset=Channel.objects.none(),
        label="Subject tag",
        help_text="Choose the subject channel this announcement belongs to.",
    )

    class Meta:
        model = Announcement
        fields = (
            "subject_channel",
            "title",
            "body",
            "tag",
            "class_status",
            "event_date",
            "event_time",
            "location_or_link",
        )
        widgets = {
            "body": forms.Textarea(attrs={"rows": 5}),
            "event_date": forms.DateInput(attrs={"type": "date"}),
            "event_time": forms.TimeInput(attrs={"type": "time"}),
            "location_or_link": forms.TextInput(
                attrs={"placeholder": "Room, venue, or resource link"}
            ),
        }

    def __init__(self, *args, server=None, **kwargs):
        super().__init__(*args, **kwargs)

        if server is not None:
            self.fields["subject_channel"].queryset = (
                Channel.objects.filter(
                    server=server,
                    channel_type=ChannelType.SUBJECT,
                ).order_by("name")
            )

    def clean(self):
        cleaned_data = super().clean()

        event_date = cleaned_data.get("event_date")
        event_time = cleaned_data.get("event_time")

        tag = cleaned_data.get("tag")
        if tag in CALENDAR_TAGS:
            if not event_date:
                self.add_error(
                    "event_date",
                    "An announcement date is required.",
                )
            if not event_time:
                self.add_error(
                    "event_time",
                    "An announcement time is required.",
                )
        elif event_date and not event_time:
            self.add_error(
                "event_time",
                "Provide a date and time together, or leave both blank.",
            )
        elif event_time and not event_date:
            self.add_error(
                "event_date",
                "Provide a date and time together, or leave both blank.",
            )

        if (
            tag == AnnouncementTag.CLASS_STATUS
            and not cleaned_data.get("class_status")
        ):
            self.add_error(
                "class_status",
                "Select a class status.",
            )

        return cleaned_data
