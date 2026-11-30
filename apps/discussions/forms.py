
"""Forms for class discussion threads."""

import uuid

from django import forms

from apps.discussions.anonymity.forms import AnonymityFormMixin


class ThreadCreateForm(AnonymityFormMixin, forms.Form):
    """Validate a new discussion thread."""

    title = forms.CharField(
        label="Question title",
        max_length=255,
        strip=True,
        error_messages={
            "required": "Please enter a question title.",
            "max_length": "The title cannot exceed 255 characters.",
        },
    )
    body = forms.CharField(
        label="Question details",
        strip=True,
        max_length=10000,
        widget=forms.Textarea(
            attrs={
                "rows": 8,
                "placeholder": "Describe your question or discussion topic...",
            }
        ),
        error_messages={
            "required": "Please enter your question details.",
            "max_length": "The question details cannot exceed 10,000 characters.",
        },
    )


class ReplyCreateForm(AnonymityFormMixin, forms.Form):
    """Validate a single-level reply."""

    submission_key = forms.UUIDField(
        initial=uuid.uuid4,
        widget=forms.HiddenInput,
    )
    body = forms.CharField(
        label="Reply",
        strip=True,
        max_length=10000,
        widget=forms.Textarea(
            attrs={"rows": 5, "placeholder": "Write a reply..."}
        ),
        error_messages={
            "required": "Please enter a reply.",
            "max_length": "The reply cannot exceed 10,000 characters.",
        },
    )


class ThreadEditForm(forms.Form):
    """Validate an authored thread update."""

    revision = forms.DateTimeField(widget=forms.HiddenInput)
    title = forms.CharField(max_length=255, strip=True)
    body = forms.CharField(max_length=10000, strip=True, widget=forms.Textarea)


class ReplyEditForm(forms.Form):
    """Validate an authored reply update."""

    revision = forms.DateTimeField(widget=forms.HiddenInput)
    body = forms.CharField(max_length=10000, strip=True, widget=forms.Textarea)
