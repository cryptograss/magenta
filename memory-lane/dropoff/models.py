import uuid

from django.db import models


class Drop(models.Model):
    """One link somebody dropped off, and how far it has come (dropoff/along.py moves it).

    It holds what the source says of the video, what the model made of that, and the delivery-kid draft its bytes are
    in. Nothing is on PickiPedia until its person has looked the card over: then its ReleaseDraft page is made, and
    what was a guess is theirs."""
    ASKED, FETCHING, LAPTOP, HERE, READ, FILED, OUT, FAILED, LEFT = (
        'asked', 'fetching', 'laptop', 'here', 'read', 'filed', 'out', 'failed', 'left')
    STATES = [(ASKED, 'waiting its turn'), (FETCHING, 'on its way to delivery-kid'),
              (LAPTOP, 'needs your computer'), (HERE, 'being read'), (READ, 'ready for a look'),
              (FILED, 'draft on PickiPedia'), (OUT, 'published'), (FAILED, "didn't come"), (LEFT, 'left out')]
    MOVING = (ASKED, FETCHING, HERE)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    by = models.CharField(max_length=100, db_index=True, help_text='Who dropped it, by their name here.')
    wiki_name = models.CharField(max_length=255, help_text='Their PickiPedia name: whose upload it is.')
    url = models.URLField(max_length=2000)
    several = models.BooleanField(default=False, help_text='A playlist or a channel: a link to links.')
    words = models.TextField(blank=True, help_text='What was typed around the links.')
    state = models.CharField(max_length=12, choices=STATES, default=ASKED, db_index=True)
    note = models.TextField(blank=True, help_text='What went wrong, or what wants doing.')
    percent = models.FloatField(null=True, blank=True)
    draft = models.CharField(max_length=36, blank=True, help_text="delivery-kid's draft id.")
    source = models.JSONField(default=dict, blank=True, help_text='What the source says of it.')
    files = models.JSONField(default=list, blank=True, help_text="delivery-kid's analysis of the file.")
    card = models.JSONField(default=dict, blank=True, help_text='What it is: the guess, then what its person said.')
    how = models.CharField(max_length=20, blank=True, help_text="'model' or 'plain': who made the guess.")
    cid = models.CharField(max_length=100, blank=True)
    asked_at = models.DateTimeField(null=True, blank=True, help_text='When delivery-kid was asked to fetch it.')
    looked_at = models.DateTimeField(null=True, blank=True, help_text='When delivery-kid was last asked about it.')
    busy_until = models.DateTimeField(null=True, blank=True, help_text='Somebody is moving it along until then.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at', 'url']

    @property
    def title(self):
        return self.card.get('title') or self.source.get('source_title') or self.url
