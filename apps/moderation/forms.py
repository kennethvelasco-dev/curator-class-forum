"""Forms for reporting content and reviewing moderation reports."""

import uuid

from django import forms

from apps.moderation.models import (
    AbuseOfAuthorityReport,
    ModerationOutcome,
    ReportReason,
)


class ContentReportForm(forms.Form):
    submission_key = forms.UUIDField(
        initial=uuid.uuid4,
        widget=forms.HiddenInput,
    )
    reason = forms.ChoiceField(choices=ReportReason.choices)
    description = forms.CharField(
        required=False,
        max_length=4000,
        strip=True,
        widget=forms.Textarea(
            attrs={
                "rows": 5,
                "maxlength": 4000,
            }
        ),
    )

    def clean_description(self):
        description = self.cleaned_data["description"].strip()
        if "\x00" in description:
            raise forms.ValidationError(
                "The description cannot contain null characters."
            )
        return description


class AbuseOfAuthorityReportForm(forms.ModelForm):
    submission_key = forms.UUIDField(
        initial=uuid.uuid4,
        widget=forms.HiddenInput,
    )

    class Meta:
        model = AbuseOfAuthorityReport
        fields = ("description",)
        widgets = {
            "description": forms.Textarea(attrs={"rows": 6, "maxlength": 4000}),
        }

    def clean_description(self):
        description = self.cleaned_data["description"].strip()
        if not description:
            raise forms.ValidationError("Describe the abuse of authority.")
        if len(description) > 4000:
            raise forms.ValidationError("The description cannot exceed 4,000 characters.")
        return description


class ModerationDecisionForm(forms.Form):
    outcome = forms.ChoiceField(choices=ModerationOutcome.choices)
    reason = forms.CharField(
        max_length=2000,
        strip=True,
        widget=forms.Textarea(attrs={"rows": 5, "maxlength": 2000}),
        error_messages={"required": "A reason is required for this decision."},
    )


class AuthorityReportResolveForm(forms.Form):
    resolution_note = forms.CharField(
        max_length=2000,
        strip=True,
        widget=forms.Textarea(attrs={"rows": 5, "maxlength": 2000}),
        error_messages={"required": "A resolution note is required."},
    )

    def clean_resolution_note(self):
        note = (self.cleaned_data.get("resolution_note") or "").strip()
        if not note:
            raise forms.ValidationError("A non-empty resolution note is required.")
        if len(note) > 2000:
            raise forms.ValidationError("The resolution note cannot exceed 2,000 characters.")
        return note
        max_length=2000,
        strip=True,
class AuthorshipViewForm(forms.Form):
    submission_key = forms.UUIDField(
        initial=uuid.uuid4,
        widget=forms.HiddenInput,
    )
    reason = forms.CharField(
        max_length=2000,
        strip=True,
        widget=forms.Textarea(
            attrs={
                "rows": 5,
                "maxlength": 2000,
                "required": True,
                "minlength": 1,
            }
        ),
        error_messages={"required": "A reason is required to view authorship."},
    )
    authority_report = forms.ModelChoiceField(
        queryset=AbuseOfAuthorityReport.objects.none(),
        required=False,
        label="Abuse-of-authority report",
    )

    def __init__(self, *args, server, is_platform_admin, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["authority_report"].queryset = (
            AbuseOfAuthorityReport.objects.filter(server=server, status="open")
            .order_by("created_at", "pk")
        )
        self.fields["authority_report"].required = is_platform_admin
        if not is_platform_admin:
            del self.fields["authority_report"]

    def clean_reason(self):
        reason = (self.cleaned_data.get("reason") or "").strip()
        if not reason:
            raise forms.ValidationError(
                "A non-empty justification is required to view authorship."
            )
        if len(reason) > 2000:
            raise forms.ValidationError(
                "The justification cannot exceed 2,000 characters."
            )
        return reason
