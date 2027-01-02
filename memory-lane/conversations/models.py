"""
Conversation models for memory archive.

Structure:
- Era - groups related context heaps (e.g., "Era 0", "Era 1")
  - ContextHeap - a single context heap within an era
    - Message - messages accumulate in heaps until compacting

Message hierarchy (polymorphic):
- Message (concrete base) - common fields including content
  - Thought - signed thinking message
  - ToolUse - tool calls with parameters
  - ToolResult - tool execution results
"""

from django.db import models
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
import uuid, json, hashlib
from constant_sorrow.constants import EVENT_TYPE_WE_DO_NOT_HANDLE_YET


# ============================================================================
# Conversation Participant Models
# ============================================================================

class ConversationParticipant(models.Model):
    """
    Base model for anyone/anything that can send or receive messages.

    Participants include:
    - Thinking entities (humans, AI) - have deliberation and intention
    - Tools (slash commands, APIs) - just I/O machines
    - Oracles (blockchain data sources) - provide information
    - System components (compilers, linters, stdout) - automated responses

    Most details about a participant come from inward-pointing relationships
    from other models (messages sent, messages received, etc).
    """

    class ParticipantType(models.TextChoices):
        HUMAN = 'human', 'Human'
        AI = 'ai', 'AI'
        TOOL = 'tool', 'Tool'
        ORACLE = 'oracle', 'Oracle'
        SYSTEM = 'system', 'System'

    name = models.CharField(max_length=50, unique=True, primary_key=True)
    participant_type = models.CharField(
        max_length=20,
        choices=ParticipantType.choices,
        default=ParticipantType.HUMAN
    )

    class Meta:
        db_table = 'conversation_participants'

    def __str__(self):
        return self.name


class ThinkingEntity(ConversationParticipant):
    """
    A thinking entity - human or AI.

    Distinguished from other participants by having deliberation and intention.
    """


    is_biological_human = models.BooleanField(default=True)

    class Meta:
        db_table = 'thinking_entities'
        verbose_name_plural = 'thinking entities'


# ============================================================================
# Era and Context Heap Models
# ============================================================================

class Era(models.Model):
    """
    A named era in conversation history.

    Sometimes, this represents a time when previous context was lost or otherwise not used.
    In others, it is significant change in the runtime environment of the client(s) being used by the agent(s).
    In still others, it represents a significant "life event" or inflection point for the agents' understanding and story.

    Eras group related context heaps together.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100, unique=True)
    is_current = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'eras'
        ordering = ['created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['is_current'],
                condition=models.Q(is_current=True),
                name='unique_current_era'
            )
        ]

    def save(self, *args, **kwargs):
        if self.is_current:
            # Unset any other current era
            Era.objects.filter(is_current=True).exclude(pk=self.pk).update(is_current=False)
        super().save(*args, **kwargs)

    @classmethod
    def get_current(cls):
        """Returns the current era, or None if none is set."""
        return cls.objects.filter(is_current=True).first()

    def earliest_blockheight(self):
        """Returns the earliest blockheight from all messages in this era."""
        from django.db.models import Min
        result = Message.objects.filter(
            context_heap__era=self,
            eth_blockheight__isnull=False
        ).aggregate(earliest=Min('eth_blockheight'))
        return result['earliest']

    def latest_blockheight(self):
        """Returns the latest blockheight from all messages in this era."""
        from django.db.models import Max
        result = Message.objects.filter(
            context_heap__era=self,
            eth_blockheight__isnull=False
        ).aggregate(latest=Max('eth_blockheight'))
        return result['latest']

    def __str__(self):
        return self.name


class ContextHeapType(models.TextChoices):
    """Types of context heaps based on why they were created."""
    FRESH = 'fresh', 'Fresh conversation'
    POST_COMPACTING = 'post_compacting', 'After compacting'
    SPLIT_POINT = 'split_point', 'Context split'


class ContextHeap(models.Model):
    """
    This is the short-term memory of an AI ThinkingEntity.

    The 'heap' of context (in some circles, this is called a "Context Window") represents the
    conversational knowledge to which an LLM can have ready-access at any given prompt.

    Heaps are occasionally "compacted" in order to preserve the conversational and work flow.
    The CompactingActions represent the end of a heap and also usually the beginning of another.

    The 'type' field indicates why this context heap was created:
    - FRESH: Beginning of a new conversation
    - POST_COMPACTING: Started after a context compacting operation
    - SPLIT_POINT: Created due to export splits or model changes

    For SPLIT_POINT heaps, first_message points to the message in the parent heap
    where the split occurred (i.e., first_message.context_heap != self).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # A label from the import that made it, kept for the Cursor heaps, which have no times: every
    # other message's era is found by its block, from Cryptograss:Eras (services/eras.py).
    era = models.ForeignKey(Era, models.CASCADE, related_name='context_heaps', null=True, blank=True)
    type = models.CharField(
        max_length=20,
        choices=ContextHeapType.choices,
        default=ContextHeapType.FRESH
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def first_message(self):
        """Get the first message in this heap by message_number."""
        return self.messages.order_by('message_number').first()

    def add_event(self, event):
        """
        Add an event (Message or CompactingAction) to this heap with the next sequential message_number.

        Sets the event's context_heap and message_number (for Messages), then saves.
        For CompactingActions, just sets context_heap.
        """
        from conversations.models import Message

        if isinstance(event, Message):
            # Get the current max message_number in this heap
            last_message = self.messages.order_by('message_number').last()
            next_number = (last_message.message_number + 1) if last_message else 1

            # Set the message's heap and number
            event.context_heap = self
            event.message_number = next_number
            event.save()
        else:
            # CompactingAction - just set heap
            event.context_heap = self
            event.save()

        return event

    def check_timestamps_against_message_numbers(self):
        """
        Verify that timestamps (where they exist) are ordered consistently with message_numbers.

        Returns a dict with:
        - 'valid': bool - whether ordering is consistent
        - 'violations': list of (msg_num, timestamp, prev_msg_num, prev_timestamp) tuples
        """
        messages_with_timestamps = list(
            self.messages.filter(timestamp__isnull=False).order_by('message_number')
        )

        violations = []
        for i in range(1, len(messages_with_timestamps)):
            prev_msg = messages_with_timestamps[i-1]
            curr_msg = messages_with_timestamps[i]

            # Timestamps should increase with message_number
            if curr_msg.timestamp < prev_msg.timestamp:
                violations.append((
                    curr_msg.message_number,
                    curr_msg.timestamp,
                    prev_msg.message_number,
                    prev_msg.timestamp
                ))

        return {
            'valid': len(violations) == 0,
            'violations': violations
        }

    class Meta:
        db_table = 'context_heaps'
        ordering = ['created_at']

    def __str__(self):
        # TODO: What if there are no messages in this heap?
        return f"{self.era.name if self.era else 'No label'} - {self.get_type_display()} - Heap starting at msg #{self.first_message().message_number}"

    def parent_heap(self):
        """For SPLIT_POINT heaps, return the heap they split from."""
        if self.type != ContextHeapType.SPLIT_POINT:
            return None
        return self.first_message().context_heap  # Will be different from self

    def earliest_blockheight(self):
        """Returns the earliest blockheight from messages in this heap."""
        result = self.messages.filter(eth_blockheight__isnull=False).aggregate(
            earliest=models.Min('eth_blockheight')
        )
        return result['earliest']

    def latest_blockheight(self):
        """Returns the latest blockheight from messages in this heap."""
        result = self.messages.filter(eth_blockheight__isnull=False).aggregate(
            latest=models.Max('eth_blockheight')
        )
        return result['latest']


# ============================================================================
# Mood
# ============================================================================

class Mood(models.Model):
    """
    A Mood is what a conversation is *about*: a room people and agents share.

    It is deliberately orthogonal to the two groupings that already exist:

      Era         a phase of the relationship
      ContextHeap where a context window filled up and compacting occurred
      Mood        the subject a conversation belongs to

    A message can sit in all three. Heaps and eras are artifacts of how the
    machinery ran; a Mood is chosen by people, outlives any one session, and
    can span directories, repositories and backends.

    The slug is its name in URLs and APIs, and follows its title: renamed, a
    Mood gets a new slug, and the old one is kept as an alias (MoodAlias), so
    whatever still knows it by the old name -- a container's runner, a link --
    still finds it. The id never changes. (Until October 2026 this was a "Motion".)
    """

    slug = models.CharField(max_length=200, unique=True)
    title = models.CharField(max_length=200, blank=True)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    eth_blockheight = models.BigIntegerField(
        null=True, blank=True,
        help_text='Block height at which this Mood was opened'
    )
    # A thread (Justin, 25 Oct: "make a thread, and then choose either fresh context or to fork the existing
    # context"): a Mood like any other, opened from another. Forked, `forked_at` is when, and each agent's
    # first wake here resumes its session there as it stood then (views_moods.api_mood_sessions); fresh, it's
    # empty. Closing one is archiving it.
    thread_of = models.ForeignKey('self', models.SET_NULL, null=True, blank=True, related_name='threads')
    forked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'moods'
        ordering = ['slug']

    @classmethod
    def by_slug(cls, slug):
        """The Mood called `slug`, now or before a rename; None if none."""
        mood = cls.objects.filter(slug=slug).first()
        if mood is None:
            alias = MoodAlias.objects.filter(slug=slug).select_related('mood').first()
            mood = alias.mood if alias else None
        return mood

    @classmethod
    def by_slug_or_404(cls, slug):
        from django.http import Http404
        mood = cls.by_slug(slug)
        if mood is None:
            raise Http404('no such Mood')
        return mood

    def earliest_blockheight(self):
        """Returns the earliest blockheight from messages in this Mood."""
        return self.messages.filter(eth_blockheight__isnull=False).aggregate(
            earliest=models.Min('eth_blockheight'))['earliest']

    def latest_blockheight(self):
        """Returns the latest blockheight from messages in this Mood."""
        return self.messages.filter(eth_blockheight__isnull=False).aggregate(
            latest=models.Max('eth_blockheight'))['latest']

    def thinking_entities(self):
        """Who has spoken in this Mood -- humans and agents, not tools."""
        return ThinkingEntity.objects.filter(sent_messages__mood=self).distinct()

    def claim(self, session_id):
        """Route a session's messages into this Mood as they arrive."""
        claim, _ = MoodSession.objects.update_or_create(session_id=session_id, defaults={'mood': self})
        return claim

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        _slugs['at'] = 0.0  # a new or renamed Mood: ids are looked up afresh
        from .services.mood_cache import bust_moods_cache
        bust_moods_cache()

    def delete(self, *args, **kwargs):
        from .services.mood_cache import bust_moods_cache
        bust_moods_cache()
        super().delete(*args, **kwargs)

    _UNSET = object()

    @staticmethod
    def _part(title):
        from django.utils.text import slugify
        return slugify(title)[:60].strip('-') or 'mood'

    @property
    def local_slug(self):
        """The thread's own part of its namespaced slug, or a Mood's slug."""
        return self.slug.rsplit('.', 1)[-1]

    @property
    def label(self):
        """How it is named outside its parent's indented list: '#interfaces.threads' -> 'interfaces.threads'
        for a thread, or its title for a Mood."""
        return self.slug if self.thread_of_id else (self.title or self.slug)

    @classmethod
    def _scoped_base(cls, title, mood=None, thread_of=_UNSET):
        parent = (mood.thread_of if mood is not None else None) if thread_of is cls._UNSET else thread_of
        part = cls._part(title)
        return f'{parent.slug}.{part}' if parent is not None else part

    @classmethod
    def free_slug(cls, title, mood=None, thread_of=_UNSET):
        """A slug for `title` (namespaced as `<parent>.<name>` when a thread: Justin, 18 Nov) that names no
        other Mood in the same namespace, now or before a rename. `mood` may have its own old name back."""
        parent = (mood.thread_of if mood is not None else None) if thread_of is cls._UNSET else thread_of
        base = cls._scoped_base(title, mood=mood, thread_of=parent)
        slug, n = base, 2
        alias_scope = {'mood__thread_of__isnull': True} if parent is None else {}
        while ((parent is None and slug in PAGE_SLUGS)
               or cls.objects.filter(slug=slug).exclude(pk=getattr(mood, 'pk', None)).exists()
               or MoodAlias.objects.filter(slug=slug, **alias_scope).exclude(mood=mood).exists()):
            slug, n = f'{base}-{n}', n + 1
        return slug

    @classmethod
    def holder(cls, title, mood=None, thread_of=_UNSET):
        """Who already goes by `title`'s slug in this namespace, other than `mood`: a Mood (by its name now or
        one from before a rename), 'page' for a page of the site's own, or None when it's free. Within one Mood
        a thread name is had once, open or closed; different Moods may have threads of the same name (Justin,
        18 Nov: '#interfaces.threads')."""
        parent = (mood.thread_of if mood is not None else None) if thread_of is cls._UNSET else thread_of
        slug = cls._scoped_base(title, mood=mood, thread_of=parent)
        if parent is None and slug in PAGE_SLUGS:
            return 'page'
        other = cls.objects.filter(slug=slug).exclude(pk=getattr(mood, 'pk', None)).first()
        if other is None:
            alias_scope = {'mood__thread_of__isnull': True} if parent is None else {}
            alias = MoodAlias.objects.filter(slug=slug, **alias_scope).exclude(mood=mood).select_related('mood').first()
            other = alias.mood if alias else None
        return other

    def _reprefix_threads(self, seen=None):
        """Keep every thread under this Mood namespaced under its slug now, with old slugs kept as aliases."""
        seen = set() if seen is None else seen
        if self.pk in seen:
            return
        seen.add(self.pk)
        for child in list(self.threads.all()):
            want = Mood.free_slug(child.title or child.local_slug, child, thread_of=self)
            if want != child.slug:
                MoodAlias.objects.update_or_create(slug=child.slug, defaults={'mood': child})
                MoodAlias.objects.filter(slug=want, mood=child).delete()
                child.slug = want
                child.save(update_fields=['slug'])
            child._reprefix_threads(seen)

    def rename(self, title, description=None):
        """A new title, and the slug that goes with it; the old slug becomes an alias."""
        self.title = title
        if description is not None:
            self.description = description
        slug = Mood.free_slug(title, self)
        changed = slug != self.slug
        if changed:
            MoodAlias.objects.update_or_create(slug=self.slug, defaults={'mood': self})
            MoodAlias.objects.filter(slug=slug, mood=self).delete()  # an old name of its own, taken back
            self.slug = slug
        self.save()
        if changed:
            self._reprefix_threads()

    def move_to(self, parent):
        """Move this thread under `parent`, updating its namespaced slug (and its own threads') and keeping
        its old slug as an alias."""
        self.thread_of = parent
        slug = Mood.free_slug(self.title or self.local_slug, self, thread_of=parent)
        changed = slug != self.slug
        if changed:
            MoodAlias.objects.update_or_create(slug=self.slug, defaults={'mood': self})
            MoodAlias.objects.filter(slug=slug, mood=self).delete()
            self.slug = slug
            self.save(update_fields=['thread_of', 'slug'])
        else:
            self.save(update_fields=['thread_of'])
        self._reprefix_threads()

    def __str__(self):
        return self.title or self.slug


_slugs = {'at': 0.0, 'by_id': {}}


# Addresses under /moods/ that are pages of their own (urls.py), not a Mood: a Mood titled so is slugged -2.
PAGE_SLUGS = {'settings', 'share'}


def mood_slug(mood_id):
    """The slug a Mood goes by now, from its id (None for None). Kept a few
    seconds per process: there are few Moods, and a rename shows soon enough."""
    import time
    if mood_id is None:
        return None
    if mood_id not in _slugs['by_id'] or time.monotonic() - _slugs['at'] > 5:
        _slugs['by_id'] = dict(Mood.objects.values_list('id', 'slug'))
        _slugs['at'] = time.monotonic()
    return _slugs['by_id'].get(mood_id)


class MoodAlias(models.Model):
    """A slug a Mood went by before it was renamed: still found by it."""

    slug = models.CharField(max_length=200, unique=True)
    mood = models.ForeignKey(Mood, models.CASCADE, related_name='aliases')
    retired_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from .services.mood_cache import bust_moods_cache
        bust_moods_cache()

    def delete(self, *args, **kwargs):
        from .services.mood_cache import bust_moods_cache
        bust_moods_cache()
        super().delete(*args, **kwargs)

    class Meta:
        db_table = 'mood_aliases'


class MoodSession(models.Model):
    """A runtime session claimed by a Mood.

    Sessions are instances of a process; Moods are subjects. One Mood
    collects as many sessions as the subject needed -- across compactions,
    resumes, machines, people and backends.

    This exists so routing happens at import time. A message lands in its
    Mood as it arrives, rather than being swept up by a later pass, which
    means a Mood is live rather than periodically reconciled.
    """

    session_id = models.UUIDField(primary_key=True)
    mood = models.ForeignKey(Mood, models.CASCADE, related_name='claimed_sessions')
    claimed_at = models.DateTimeField(auto_now_add=True)
    # Whether the runner woke this session with the agent's full tools (a wake
    # a trusted person asked for, or one such an agent's mention started).
    # None: not said (a terminal session, or an older runner).
    full_tools = models.BooleanField(null=True, blank=True)

    class Meta:
        db_table = 'mood_sessions'
        ordering = ['claimed_at']

    @classmethod
    def mood_for(cls, session_id):
        """The Mood claiming this session, or None. Used by importers."""
        if not session_id:
            return None
        claim = cls.objects.filter(session_id=session_id).select_related('mood').first()
        return claim.mood if claim else None

    @classmethod
    def claim_by_history(cls, session_id, message_uuid):
        """Claim an unclaimed session for the Mood of a message it carries.

        A resumed or forked session starts by copying its predecessor's
        history under the original uuids. When one of those is already in a
        Mood, the new session is a continuation of it and belongs there
        too; the copied lines come first, so the claim lands before the
        session's own new messages are imported. This is how a turn woken by
        the poller finds its way back into the Mood. Returns the Mood or
        None.
        """
        if not session_id or not message_uuid:
            return None
        row = Message.objects.filter(id=message_uuid).values('session_id', 'mood_id').first()
        if row is None or str(row['session_id']) == str(session_id):
            return None
        # Where that session lives now, if it has been claimed since; the
        # message's own Mood only if not.
        current = cls.mood_for(row['session_id'])
        mood_id = current.pk if current else row['mood_id']
        if mood_id is None:
            return None
        claim, _ = cls.objects.get_or_create(session_id=session_id, defaults={'mood_id': mood_id})
        return claim.mood

    def __str__(self):
        return f"{self.session_id} → {self.mood_id}"


# ============================================================================
# Message Models (Polymorphic)
# ============================================================================

class Message(models.Model):
    """
    Base class for all message types.

    All messages have content (JSONField to handle both text and structured data).
    All messages belong to a context heap.
    Messages can optionally have a parent for threading.
    """

    # Identity (from client)
    id = models.UUIDField(primary_key=True)
    message_number = models.IntegerField(null=True, blank=True)

    # Content - all messages have content
    content = models.JSONField()

    # Context - all messages belong to a heap
    context_heap = models.ForeignKey('ContextHeap', models.CASCADE, related_name='messages', null=True, blank=True)

    # Subject - what this message is about, independent of where the context
    # window happened to end. Nullable: most of the corpus predates Moods,
    # and SET_NULL so that retiring a Mood never destroys messages.
    mood = models.ForeignKey('Mood', models.SET_NULL, related_name='messages', null=True, blank=True)

    @property
    def mood_slug(self):
        """Its Mood's slug now (the key is its id, which never changes)."""
        return mood_slug(self.mood_id)

    # Threading - optional parent for message chains
    parent = models.ForeignKey('self', models.CASCADE, related_name='children', null=True, blank=True)
    looking_for_parent_id = models.UUIDField(null=True, blank=True, help_text='UUID of parent that was not found during import')

    # Participants
    sender = models.ForeignKey(ConversationParticipant, models.CASCADE, related_name='sent_messages')
    recipients = models.ManyToManyField(ConversationParticipant, related_name='received_messages')

    # Session context
    session_id = models.UUIDField(null=True, blank=True)

    # Temporal tracking
    timestamp = models.BigIntegerField(null=True, blank=True)
    eth_blockheight = models.BigIntegerField(null=True, blank=True)
    eth_block_offset = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    # Full-text vector, kept as text: tsvector is PostgreSQL-only, and SQLite
    # (the test harness) has no such column type. The migration that populates
    # this and adds the GIN indexes is PostgreSQL-guarded (0042_search_vectors);
    # search code reads it there and falls back to scans elsewhere.
    search_vector = models.TextField(null=True, blank=True)

    # Metadata
    model_backend = models.CharField(max_length=100, null=True, blank=True)
    effort = models.CharField(max_length=20, null=True, blank=True)  # e.g. 'high', 'xhigh', 'max'
    stop_reason = models.CharField(max_length=50, null=True, blank=True)
    source_file = models.CharField(max_length=255, null=True, blank=True)
    missing_from_markdown = models.BooleanField(default=False)

    # Usage tracking
    input_tokens = models.IntegerField(null=True, blank=True)
    output_tokens = models.IntegerField(null=True, blank=True)
    cache_creation_input_tokens = models.IntegerField(null=True, blank=True)
    cache_read_input_tokens = models.IntegerField(null=True, blank=True)
    # What the call cost in dollars, as its harness reported it (Pi does, at the vendor's
    # prices; Claude Code doesn't, and the page prices its tokens instead).
    cost_usd = models.FloatField(null=True, blank=True)

    # Flags
    is_sidechain = models.BooleanField(default=False)
    is_synthetic_error = models.BooleanField(default=False)  # Claude Code synthetic error response
    is_retry = models.BooleanField(default=False)  # User retry due to timeout/error
    is_continuation_message = models.BooleanField(default=False)  # System-injected summary at start of post-compact session
    apparent_duplicate = models.BooleanField(default=False, help_text='True if this message was encountered again during import with different content (likely whitespace differences)')

    # Environment context
    cwd = models.TextField(null=True, blank=True)
    git_branch = models.CharField(max_length=255, null=True, blank=True)
    client_version = models.CharField(max_length=50, null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['session_id', 'timestamp']),
            models.Index(fields=['sender']),
            models.Index(fields=['mood', 'created_at']),
            # A poll of a Mood asks, per agent, for its latest row here (context, settings changed since,
            # its activity) and, per Mood, for its pins, polls and reactions by source: without these each
            # ask walked the Mood's rows (measured 6 Nov: 1.4 to 5.4 s a poll, Server-Timing).
            models.Index(fields=['mood', 'sender', 'created_at'], name='message_mood_sender_at'),
            models.Index(fields=['sender', 'created_at'], name='message_sender_at'),
            models.Index(fields=['mood', 'source_file'], name='message_mood_source'),
            # stamp_blockheights looks for these every few minutes; without
            # this each look is a full scan.
            models.Index(fields=['timestamp'], condition=models.Q(eth_blockheight__isnull=True),
                         name='message_unstamped_ts'),
        ]
        unique_together = [['context_heap', 'message_number']]

    def __str__(self):
        recipient_names = ','.join(r.name for r in self.recipients.all()) if self.pk else '?'
        return f"{self.sender}→{recipient_names} at {self.timestamp}: {str(heap.messages.all()[0].content)[:40]}"

    @property
    def has_children(self):
        """Check if this message has any children."""
        return hasattr(self, 'children') and self.children.exists()

    def get_descendants(self):
        """Recursively get all descendants of this message."""
        if not hasattr(self, 'children'):
            return []
        descendants = []
        for child in self.children.all():
            descendants.append(child)
            descendants.extend(child.get_descendants())
        return descendants
    
    def set_parent_id(self, parent_id):
        # Get parent if exists
        parent_uuid = uuid.UUID(parent_id)
        try:
            self.parent = Message.objects.get(id=parent_uuid)
            found = True
        except Message.DoesNotExist:
            # Parent doesn't exist yet - store UUID for later linking
            self.looking_for_parent_id = parent_uuid
            found = False
        self.save()
        return found

    @staticmethod
    def sanitize_content(content):
        """
        Remove null bytes and other problematic characters from content.
        PostgreSQL JSON fields cannot contain \u0000 (null bytes).
        """
        if isinstance(content, str):
            # Remove null bytes
            content = content.replace('\x00', '')
        elif isinstance(content, list):
            content = [Message.sanitize_content(item) for item in content]
        elif isinstance(content, dict):
            return {k: Message.sanitize_content(v) for k, v in content.items()}
        return content

    @classmethod
    def detect_event_type_claude_code_v2(cls, event_line):
        """
        Takes a line from a claude code vs JSONL file, returns its message type.
        """
        try:
            event = json.loads(event_line)
        except json.JSONDecodeError:
            raise

        if event['type'] == 'summary':
            event_type = "summary"
        elif event['type'] == 'system':
            if event['subtype'] == "compact_boundary":
                event_type = "compact_boundary"
            elif event['subtype']:
                event_type = "local_command"
            else:
                raise RuntimeError("What other system types are there?")
        elif event['type'] == 'file-history-snapshot':
            event_type = 'file-history-snapshot'
            event['uuid'] = event['messageId']
        elif 'message' not in event:
            # Session metadata (attachment, custom-title, agent-name, mode,
            # pr-link, queue-operation, ...), which newer clients write
            # alongside the conversation. Not a message; skip it quietly
            # rather than raise KeyError on every batch (#13).
            return EVENT_TYPE_WE_DO_NOT_HANDLE_YET, False
        else:
            message = event['message']
            role = message['role']
            content = message['content']

            # Check if content is a string (command messages, uncertain messages)
            if type(content) == str:
                # Check if it's a command pattern
                if event.get('isCompactSummary') or content.startswith("This session is being continued"):
                    # The summary a compacted session goes on from: newer
                    # clients write it as a plain string, and flag it.
                    event_type = "continuation"
                elif content.startswith("<command"):
                    event_type = "command"
                elif content.startswith("<local-command-stdout"):
                    event_type = "command result - success"
                else:
                    # It seems like this scenario can happen when a message wasn't successfully sent
                    # due to a client error or network problem.
                    event_type = "uncertain message"
                return event_type, event
            
            if content[0]['type'] == 'image':
                # TODO: Handle image attachments.
                return EVENT_TYPE_WE_DO_NOT_HANDLE_YET, False

            # Content is an array - check if it has multiple items
            if len(content) > 1:
                if content[-1]['type'] == "tool_use":
                    # This is a tool use with arbitrary amounts of thinking/text preamble before it
                    event_type = "tool use with preamble"
                elif content[-1]['type'] == "text":
                    # This is a response with thinking/deliberation before the final text
                    event_type = "thought-out response"
                elif content[0]['type'] == 'image':
                    # event_type = "message with image attachment"
                    event_type = EVENT_TYPE_WE_DO_NOT_HANDLE_YET
                else:
                    raise RuntimeError("Content has more than one member.  Not sure what to do.")
                return event_type, event

            first_content = content[0]

            if first_content['type'] == 'text':
                if first_content['text'].startswith("This session is being continued"):
                    # TODO: Modify participants?  #12
                    event_type = "continuation"
                elif first_content['text'].startswith("Caveat: The messages below were generated by the user"):
                    event_type = "caveat"
                elif first_content['text'].startswith("<command"):
                    event_type = "command"
                elif first_content['text'].startswith("<local-command-stdout"):
                    event_type = "command result - success"
                else:
                    event_type = "regular message"
            ######
            ### All the types other than "text", where we have some strucutred data to determine type.
            ######
            elif first_content['type'] == 'thinking':
                event_type = "thought"
            elif first_content['type'] == 'tool_use':
                event_type = "tool use"
            elif first_content['type'] == 'tool_result':
                event_type = "tool result"
            else:
                assert False

        return event_type, event
    
    def has_no_parent_wants_no_parent(self):
        return self.parent is None and self.looking_for_parent_id is None

    def highest_known_parent(self):
        parent = self.parent
        while True:
            if parent.parent is None:
                return parent
            else:
                parent = parent.parent
        return parent

    @classmethod
    def _store_raw_content(cls, message, json_data, extra_fields):
        """Helper to store raw JSON for a message."""
        from django.contrib.contenttypes.models import ContentType
        from conversations.models import RawImportedContent
        import uuid as uuid_lib

        # Sanitize raw_data to remove null bytes before storing
        sanitized_data = cls.sanitize_content(json_data)

        message_ct = ContentType.objects.get_for_model(message)
        RawImportedContent.objects.create(
            id=uuid_lib.uuid4(),
            content_type=message_ct,
            object_id=message.id,
            raw_data=sanitized_data,
            source_file_id=extra_fields.get('source_file_id')
        )


class Thought(Message):
    """
    Thinking message - represents the interal monologue of an AI ThinkingEntity.

    These are apparently sometimes signed (perhaps cryptographically?) by the vendor of LLM clients.
    """

    signature = models.TextField()

    def __str__(self):
        preview = str(self.content)[:50] + '...' if len(str(self.content)) > 50 else str(self.content)
        return f"[Thought] {preview}"


class ToolUse(Message):
    """
    Tool call message.

    Records when the assistant calls a tool with specific parameters.
    Links to ToolResult via tool_id.
    """

    tool_name = models.CharField(max_length=100)
    tool_id = models.CharField(max_length=100)  # "toolu_01Eu..." - not globally unique, only unique within conversation

    def __str__(self):
        return f"[ToolUse] {self.tool_name} ({self.tool_id})"

    def get_result(self):
        """Get the corresponding ToolResult message."""
        try:
            return ToolResult.objects.get(tool_use_id=self.tool_id)
        except ToolResult.DoesNotExist:
            return None


class ToolResult(Message):
    """
    Tool execution result.

    Links back to the ToolUse message via tool_use_id.
    Content contains output/stdout/stderr as JSON.
    """

    tool_use_id = models.CharField(max_length=100, db_index=True)  # Links to ToolUse.tool_id
    is_error = models.BooleanField(default=False)

    def __str__(self):
        status = "ERROR" if self.is_error else "OK"
        preview = str(self.content)[:50] + '...' if len(str(self.content)) > 50 else str(self.content)
        return f"[ToolResult] {status}: {preview}"

    def get_tool_use(self):
        """Get the corresponding ToolUse message."""
        try:
            return ToolUse.objects.get(tool_id=self.tool_use_id)
        except ToolUse.DoesNotExist:
            return None


# ============================================================================
# Compacting Action
# ============================================================================

class CompactingActionManager(models.Manager):
    """Custom manager for CompactingAction with smart lookup methods."""

    def get_or_create_by_id_or_message(self, id_or_message, **defaults):
        """
        Get or create a CompactingAction by either a UUID or Message object.

        This method intelligently searches for an existing CompactingAction:
        1. If a Message object is provided, checks if it has a related CompactingAction
        2. If a UUID is provided, checks for CAs with that ending_message or looking_for_ending_message
        3. If found and orphaned (looking_for_ending_message set), links the message
        4. If not found, creates a new CA with the provided defaults

        Args:
            id_or_message: Either a UUID object or a Message instance
            **defaults: Default field values for creating new CompactingAction

        Returns:
            tuple: (CompactingAction instance, created_bool)

        Examples:
            # By Message object
            ca, created = CompactingAction.objects.get_or_create_by_id_or_message(
                message_obj,
                compact_trigger='manual'
            )

            # By UUID
            ca, created = CompactingAction.objects.get_or_create_by_id_or_message(
                uuid.UUID('...'),
                compact_trigger='auto'
            )
        """
        from uuid import UUID

        if type(id_or_message) == str:
            id_or_message = UUID(id_or_message)

        # Determine if we have a Message or UUID
        if isinstance(id_or_message, Message):
            message = id_or_message
            message_id = message.id
        elif isinstance(id_or_message, UUID):
            message_id = id_or_message
            try:
                message = Message.objects.get(id=message_id)
            except Message.DoesNotExist:
                message = None
        else:
            raise TypeError(f"Expected Message or UUID, got {type(id_or_message)}")

        # Try to find existing CompactingAction
        compacting_action = None

        # First, check if there's a CA with this as its ending_message FK
        if message:
            try:
                compacting_action = self.get(ending_message=message)
            except self.model.DoesNotExist:
                pass

        # Second, check if there's an orphaned CA looking for this message ID
        if not compacting_action:
            try:
                compacting_action = self.get(looking_for_ending_message=message_id)
            except self.model.DoesNotExist:
                pass

        # If we found an orphaned CA and now have the message, link it
        if compacting_action and message:
            compacting_action.ending_message = message
            compacting_action.looking_for_ending_message = None  # Clear the orphan flag  # TODO: Do we want this?  Are we looking it up anywhere?
            compacting_action.context_heap = message.context_heap  # TODO: This doesn't seem DRY.  Not sure what else to do yet.
            compacting_action.save(update_fields=['ending_message', 'looking_for_ending_message'])

        # If we found a CA (orphaned or not), return it
        if compacting_action:
            created = False
        else:
            created = True

        if created:
            # No existing CA found - create a new one
            create_kwargs = defaults.copy()

            if message:
                # We have the message, set the FK
                create_kwargs['ending_message'] = message
                if message.context_heap:
                    create_kwargs['context_heap'] = message.context_heap  # Don't love it; this can be a method or something.
            else:
                # Message doesn't exist yet, mark as looking for it
                create_kwargs['looking_for_ending_message'] = message_id

            compacting_action = self.create(**create_kwargs)

        if compacting_action.ending_message:
                if not compacting_action.context_heap:
                    # TODO: Restore this assertion - is this an impossible siutaiton or not?
                    assert False
                    pass

        return compacting_action, created


class CompactingAction(models.Model):
    """
    Records when a context heap was closed via compacting.

    Points to the ContextHeap that was closed.
    Not all context heaps have a CompactingAction - some end naturally.

    context_heap can be null during import when we find summaries before
    we've imported the context heap they belong to.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    context_heap = models.OneToOneField(
        ContextHeap,
        models.CASCADE,
        null=True,
        blank=True,
        related_name='compacting_action'
    )

    ending_message = models.OneToOneField(
        Message,
        models.SET_NULL,
        null=True,
        blank=True,
        related_name='compacting_action_ending_here',
        db_column='ending_message_fk_id'  # Temporary name to avoid conflict during migration
    )
    looking_for_ending_message = models.UUIDField(null=True, blank=True, help_text='UUID of ending message that was not found during import')

    continuation_message = models.ForeignKey(
        Message,
        models.SET_NULL,
        null=True,
        blank=True,
        related_name='continuation_for_compacting_action'
    )  # The system-injected summary message at start of next heap
    compact_trigger = models.CharField(max_length=50, null=True, blank=True)
    pre_compact_tokens = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = CompactingActionManager()

    class Meta:
        db_table = 'compacting_actions'

    def __str__(self):
        trigger = self.compact_trigger or 'unknown'
        tokens = f"{self.pre_compact_tokens:,}" if self.pre_compact_tokens else '?'
        heap = f"heap {str(self.context_heap_id)[:8]}" if self.context_heap else "orphaned"
        return f"Compact ({trigger}, {tokens} tokens, {heap})"

    def get_boundary_message(self):
        """Get the message at the compact boundary (leaf message)."""
        if not self.compact_boundary_message_id:
            return None
        try:
            return Message.objects.get(id=self.compact_boundary_message_id)
        except Message.DoesNotExist:
            return None

    @classmethod
    def from_jsonl_claude_code_v2(cls, event, ending_message_id, summary, context_heap=None):
        """
        Create or get CompactingAction from Claude Code v2 summary data with deduplication.

        Generates deterministic UUID from summary data hash to prevent duplicates on reimport.

        Args:
            summary_data: Dict with keys like:
                - summary: Text summary of the compact
                - leafUuid: UUID of the compact boundary message
                - type: Should be 'summary'
            **extra_fields: Additional fields like context_heap, ending_message_id, continuation_message

        Returns:
            tuple: (compacting_action, created_bool)

        Example summary_data:
            {
                "type": "summary",
                "summary": "Discussion about memory systems and...",
                "leafUuid": "00000000-0000-0000-0000-000000000003"
            }
        """
        # Generate deterministic ID from hash of summary data
        canonical_json = json.dumps(event, sort_keys=True)
        hash_digest = hashlib.sha256(canonical_json.encode()).digest()
        ca_id = uuid.UUID(bytes=hash_digest[:16])

        try:
            # Did we already make a CompactingAction from a compact boundary?
            CompactingAction.objects.get(compact_boundary_message_id=ending_message_id)
            assert False
        except CompactingAction.DoesNotExist:
            pass
        
        if context_heap is not None:
            try:
                existing_compacting_action_for_this_heap = CompactingAction.objects.get(context_heap=context_heap)
            except CompactingAction.MultipleObjectsReturned:
                # We _already_ have more than one compacting action for this heap - this isn't supposed to be possible.
                existing_cas = CompactingAction.objects.filter(context_heap=context_heap)
                print(f"\n{'='*60}")
                print(f"ERROR: Heap {str(context_heap.id)[:8]} already has {existing_cas.count()} CompactingActions!")
                print(f"{'='*60}")
                for existing_ca in existing_cas:
                    print(f"  Existing CA {str(existing_ca.id)[:8]}:")
                    print(f"    ending_message_id: {str(existing_ca.ending_message_id)[:8] if existing_ca.ending_message_id else 'None'}")
                    print(f"    compact_boundary_message_id: {str(existing_ca.compact_boundary_message_id)[:8] if existing_ca.compact_boundary_message_id else 'None'}")
                    print(f"    summary: {existing_ca.summary[:80] if existing_ca.summary else 'None'}...")
                print(f"\nTrying to create NEW CA:")
                print(f"  ending_message_id: {str(ending_message_id)[:8] if ending_message_id else 'None'}")
                print(f"  summary from event: {event.get('summary', 'N/A')[:80]}...")
                print(f"\nHeap info:")
                print(f"  Messages in heap: {context_heap.messages.count()}")
                first = context_heap.first_message()
                last = context_heap.messages.order_by('message_number').last()
                if first:
                    print(f"  First message: {str(first.id)[:8]} (msg #{first.message_number})")
                if last:
                    print(f"  Last message: {str(last.id)[:8]} (msg #{last.message_number})")
                print(f"{'='*60}\n")
                raise RuntimeError("Multiple CompactingActions for same heap - see debug output above")
            except CompactingAction.DoesNotExist:
                existing_compacting_action_for_this_heap = None

        if context_heap and existing_compacting_action_for_this_heap:
            ####
            # TODO: This heap has probably already been compacted and we failed to start a new one.abs
            # There's probably a new one one here:
            print(f"ContextHeap {context_heap.id} is already compacted with {context_heap.messages.count()} messages.")
            print(f"...but {event} is triggering another compact for it.")
            
            if type(event) == dict:
                print(f"Summary is a dict: {event}")
            else:
                parent = event.parent
                print(f"Parent's heap is {parent.context_heap.id}")

            try:
                previous_compacting_action = event.parent.context_heap.compacting_action
                assert False
                #### Say something about previous compacting action
            except ContextHeap.compacting_action.RelatedObjectDoesNotExist:
                print("Parent's heap is not compacted - is that the heap we're supposed to be compacting?!")
            except AttributeError:
                #### The event is probably a dict (a summary) and doesn't even have a parent.
                pass

            existing_ender_id = existing_compacting_action_for_this_heap.ending_message_id
            new_ender_id = event['leafUuid']

            existing_ender = Message.objects.get(id=existing_ender_id)
            new_ender = Message.objects.get(id=new_ender_id)

            probably_a_heap_opener_in_here = context_heap.messages.all()

            # Check if both enders are in this heap
            existing_ender_in_heap = existing_ender in probably_a_heap_opener_in_here
            new_ender_in_heap = new_ender in probably_a_heap_opener_in_here

            print("#####################################")
            print(f"EXISTING ENDER: {str(existing_ender_id)[:8]} - msg #{existing_ender.message_number if existing_ender_in_heap else 'NOT IN HEAP'}")
            print(f"NEW ENDER:      {str(new_ender_id)[:8]} - msg #{new_ender.message_number if new_ender_in_heap else 'NOT IN HEAP'}")

            if existing_ender_in_heap and new_ender_in_heap:
                if existing_ender.message_number < new_ender.message_number:
                    print(f"EXISTING ENDER comes FIRST (msg #{existing_ender.message_number} < #{new_ender.message_number})")
                    print(f"→ New ender should probably start a new heap")
                else:
                    print(f"NEW ENDER comes FIRST (msg #{new_ender.message_number} < #{existing_ender.message_number})")
                    print(f"→ Existing ender should probably start a new heap")
            elif existing_ender_in_heap:
                print(f"Only EXISTING ENDER is in this heap")
            elif new_ender_in_heap:
                print(f"Only NEW ENDER is in this heap")
            else:
                print(f"NEITHER ender is in this heap?!")

            print(f"\n{len(probably_a_heap_opener_in_here)} events in heap - one of them is probably an unrecognized heap opener.")
            print("------------==========---------")
            for counter, possible_opener in enumerate(probably_a_heap_opener_in_here):
                marker = ""
                if possible_opener.id == existing_ender_id:
                    marker = " ← EXISTING ENDER"
                elif possible_opener.id == new_ender_id:
                    marker = " ← NEW ENDER"

                if possible_opener.parent is None:
                    marker += " [NO PARENT - POSSIBLE OPENER]"
                if possible_opener.is_continuation_message:
                    marker += " [CONTINUATION MSG]"

                # print('##################')
                # print(f'------EVENT {counter} ({possible_opener.__class__}) msg #{possible_opener.message_number}{marker}-------')
                # print(possible_opener.content)
                # print('##################')
            print("#####################################")
            raise ValueError("How can we compact a context heap that's already been compacted?")

        # Use get_or_create for deduplication
        compact, created = cls.objects.get_or_create(
            id=ca_id,
            defaults={
            "ending_message_id": ending_message_id,
            "summary": summary,
            "context_heap": context_heap
            }
        )

        # # Store raw JSONL data for debugging (only on creation)
        # if created:
        #     from django.contrib.contenttypes.models import ContentType
        #     compact_ct = ContentType.objects.get_for_model(compact)
        #     RawImportedContent.objects.create(
        #         id=uuid.uuid4(),
        #         content_type=compact_ct,
        #         object_id=compact.id,
        #         raw_data=event,
        #         source_file_id=extra_fields.get('source_file_id')
        #     )

        return compact, created

    def has_post_compact_messages(self):
        """Check if messages exist after the boundary in the same heap."""
        if not self.context_heap_id or not self.compact_boundary_message_id:
            return False

        boundary_msg = self.get_boundary_message()
        if not boundary_msg or not boundary_msg.message_number:
            return False

        # Check if any messages exist after the boundary in this heap
        post_compact_count = Message.objects.filter(
            context_heap_id=self.context_heap_id,
            message_number__gt=boundary_msg.message_number
        ).count()

        return post_compact_count > 0

    def split_heap(self):
        """
        Split the heap at the compact boundary.

        Creates a new POST_COMPACTING heap and moves all messages after
        the boundary to it. Returns the new heap or None if no split needed.
        """
        if not self.has_post_compact_messages():
            return None

        boundary_msg = self.get_boundary_message()
        old_heap = self.context_heap

        # Get all messages after the boundary
        post_compact_messages = Message.objects.filter(
            context_heap_id=old_heap.id,
            message_number__gt=boundary_msg.message_number
        ).order_by('message_number')

        if not post_compact_messages.exists():
            return None

        # Create new heap; its first_message() is derived from the moved messages
        new_heap = ContextHeap.objects.create(
            era=old_heap.era,
            type=ContextHeapType.POST_COMPACTING
        )

        # Move all post-compact messages to new heap
        # Reset message numbers starting from 1
        for i, msg in enumerate(post_compact_messages, start=1):
            msg.context_heap = new_heap
            msg.message_number = i
            msg.save()

        return new_heap


# ============================================================================
# Summary Model
# ============================================================================

class Summary(models.Model):
    """
    A summary generated during conversation compacting.

    These are separate from CompactingActions - they're just the AI-generated
    text summaries that appear in the JSONL export, stored for reference.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    summary_text = models.TextField()

    # Link to the actual leaf message if it exists
    leaf_message = models.ForeignKey(
        Message,
        models.SET_NULL,
        null=True,
        blank=True,
        related_name='summaries_ending_here'
    )
    looking_for_leaf_message = models.UUIDField(
        null=True,
        blank=True,
        help_text='UUID of the leaf message that was not found during import (from leafUuid)'
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'summaries'
        verbose_name_plural = 'summaries'

    def __str__(self):
        return f"Summary: {self.summary_text[:50]}..." if len(self.summary_text) > 50 else f"Summary: {self.summary_text}"


# ============================================================================
# Supporting Models
# ============================================================================

class Topic(models.Model):
    """A topic that can be tagged on messages."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100, unique=True)
    category = models.CharField(max_length=50, default='misc')
    description = models.TextField(null=True, blank=True)

    class Meta:
        db_table = 'topics'
        ordering = ['name']

    def __str__(self):
        return self.name


class MessageTopic(models.Model):
    """Many-to-many relationship between messages and topics with relevance."""

    message_id = models.UUIDField()
    topic = models.ForeignKey(Topic, models.CASCADE)
    relevance = models.IntegerField(default=5, help_text="1-10 scale")

    class Meta:
        db_table = 'message_topics'
        unique_together = ['message_id', 'topic']

    def __str__(self):
        return f"{self.message_id}: {self.topic.name} ({self.relevance})"


class Note(models.Model):
    """
    Notes about various objects (messages, context windows, eras).

    Notes are authored by thinking entities (humans or AI) and can be attached to
    any model using generic foreign keys.

    Examples: import metadata, editorial comments, corrections, context about
    incomplete conversations, compacting decisions.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # Generic foreign key to attach notes to any model
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.UUIDField()
    about = GenericForeignKey('content_type', 'object_id')

    # Who wrote this note
    from_entity = models.ForeignKey(ThinkingEntity, models.CASCADE, related_name='authored_notes')

    content = models.TextField()
    eth_blockheight = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'notes'
        indexes = [
            models.Index(fields=['content_type', 'object_id']),
        ]
        ordering = ['created_at']

    def __str__(self):
        preview = self.content[:50] + '...' if len(self.content) > 50 else self.content
        return f"Note by {self.from_entity}: {preview}"


class ConversationFile(models.Model):
    """Tracks which messages came from which conversation files."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    filename = models.CharField(max_length=255)
    file_path = models.TextField(null=True, blank=True)
    beginning_message_id = models.UUIDField(null=True, blank=True)
    ending_message_id = models.UUIDField(null=True, blank=True)
    checksum = models.CharField(max_length=64, null=True, blank=True)
    message_count = models.IntegerField(null=True, blank=True)
    imported_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'conversation_files'
        ordering = ['-imported_at']

    def __str__(self):
        return f"{self.filename} ({self.message_count} messages)"


class RawImportedContent(models.Model):
    """
    Stores raw imported data for debugging purposes.

    Can be attached to any model (Message, CompactingAction, etc.)
    to preserve the original import format for troubleshooting.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # Generic foreign key to attach to any object (nullable for orphaned content)
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE, null=True, blank=True)
    object_id = models.UUIDField(null=True, blank=True)
    about = GenericForeignKey('content_type', 'object_id')

    # The raw data as imported
    raw_data = models.JSONField()

    # Import metadata
    source_file = models.ForeignKey(ConversationFile, models.SET_NULL, null=True, blank=True, related_name='raw_imports')
    imported_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'raw_imported_content'
        indexes = [
            models.Index(fields=['content_type', 'object_id']),
        ]

    def __str__(self):
        return f"Raw data for {self.content_type} {str(self.object_id)[:8]}"


class Device(models.Model):
    """
    A browser or phone allowed to write into Moods as one person.

    Reading Moods needs nothing. Writing needs a device, enrolled one of
    two ways, which decides its tier:

      key   the person's SSH key, the one hunter knows them by
            (services/mood_auth.py): everything, including what makes
            the machines act -- waking agents, starting and archiving Moods
      wiki  signing in with PickiPedia (services/wiki_auth.py): chatting,
            and mentioning people; an @agent from a wiki device is just text

    Only a hash of the token is stored; the token lives in the device's cookie.
    """
    TIERS = (('key', 'SSH key'), ('wiki', 'PickiPedia'))

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    entity = models.ForeignKey(ThinkingEntity, models.CASCADE, related_name='devices')
    label = models.CharField(max_length=100, blank=True)
    tier = models.CharField(max_length=10, choices=TIERS, default='key')
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'devices'

    def __str__(self):
        return f"{self.entity_id} on {self.label or 'a device'}"


class ReadMark(models.Model):
    """
    How far one person has read in one Mood: the newest moment they had it
    open. Kept here rather than in a browser, so a phone knows what the
    laptop read -- every device's unread counts start from the same place.
    Only ever moves forward.
    """

    entity = models.ForeignKey(ThinkingEntity, models.CASCADE, related_name='read_marks')
    mood = models.ForeignKey('Mood', models.CASCADE, related_name='read_marks')
    seen_at = models.DateTimeField()

    class Meta:
        db_table = 'read_marks'
        constraints = [models.UniqueConstraint(fields=['entity', 'mood'], name='one_read_mark_per_person_per_mood')]


class PushSubscription(models.Model):
    """
    Where to send one device's notifications with magenta closed: the
    browser's Web Push endpoint and the keys to encrypt for it
    (services/push.py). Made when its person turns the bell on there; gone
    when they turn it off, or the push service says it's gone.
    """

    device = models.ForeignKey(Device, models.CASCADE, related_name='push_subscriptions')
    endpoint = models.TextField(unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    last_sent_at = models.DateTimeField(null=True, blank=True)
    # Beyond mentions and answers, which every bell gets: every message from
    # people, or from emergents, as this browser's person chose in its menu.
    from_people = models.BooleanField(default=False)
    from_emergents = models.BooleanField(default=False)

    class Meta:
        db_table = 'push_subscriptions'

    def __str__(self):
        return f"push to {self.device}"


class LoginCode(models.Model):
    """A one-time link that turns a proven SSH signature into a Device."""

    code_hash = models.CharField(max_length=64, primary_key=True)
    entity = models.ForeignKey(ThinkingEntity, models.CASCADE, related_name='login_codes')
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'login_codes'


class ChainHead(models.Model):
    """
    A block as it landed at the head of the chain, one row a block, the last day of them
    (conversations/services/chain_head.py; `manage.py watch_head` writes them).

    Not the record's clock: BlockAnchor is finalized and can't be reorged away; these are the
    newest blocks, a minute old at most, for counting live ("15 blocks in"). A reorg at the head
    rewrites a row, and that's fine here.
    """

    number = models.BigIntegerField(primary_key=True)
    timestamp = models.BigIntegerField(db_index=True, help_text="The block's own time, unix seconds")
    seen_at = models.DateTimeField(help_text='When the watcher heard of it')
    via = models.CharField(max_length=16, help_text="'socket' (pushed to us) or 'polling' (asked for)")

    class Meta:
        db_table = 'chain_heads'
        ordering = ['number']

    def __str__(self):
        return f"head {self.number} via {self.via}"


class BlockAnchor(models.Model):
    """
    A real Ethereum block and its timestamp, fetched from a node.

    Sparse on purpose: eth_blockheight elsewhere is interpolated between
    anchors (see conversations/services/eth_blocks.py), so the record never
    needs a node at ingest time.
    """

    number = models.BigIntegerField(primary_key=True)
    timestamp = models.BigIntegerField(db_index=True, help_text='Unix seconds')

    class Meta:
        db_table = 'block_anchors'
        ordering = ['number']

    def __str__(self):
        return f"Block {self.number} @ {self.timestamp}"


class Media(models.Model):
    """
    An image in a Mood, stored once by the hash of its bytes.

    Posted from the composer, pasted into a terminal session, or returned
    by a tool (a screenshot): messages refer to it by URL,
    /moods/media/<sha256>.<ext>, so the record's text stays text. Only
    raster formats, checked by their first bytes, never by what the
    uploader says they are.
    """

    sha256 = models.CharField(max_length=64, primary_key=True)
    mime = models.CharField(max_length=40)
    data = models.BinaryField()
    size = models.IntegerField()
    added_by = models.ForeignKey(ThinkingEntity, models.SET_NULL, null=True, blank=True, related_name='media')
    created_at = models.DateTimeField(auto_now_add=True)
    # What whoever shared it lets others do with it (services/media.LICENSES):
    # CC BY-SA 4.0 unless they made it CC0, said where it's attached.
    license = models.CharField(max_length=20, default='cc-by-sa-4.0')
    # A HEIC photo is shown as a JPEG; the photo as it was sent is kept too,
    # here (services/media.store), for whoever wants it whole (Justin, 15 Oct).
    original = models.ForeignKey('self', models.SET_NULL, null=True, blank=True, related_name='copies')

    class Meta:
        db_table = 'media'

    EXTENSIONS = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/gif': 'gif', 'image/webp': 'webp',
                  'image/heic': 'heic',  # an original, kept beside the JPEG it's shown as
                  # Voice memos, and messages read aloud (services/voice.py).
                  'audio/webm': 'webm', 'audio/ogg': 'ogg', 'audio/mp4': 'm4a', 'audio/mpeg': 'mp3',
                  'audio/wav': 'wav',
                  # A Yarn clip, kept here (services/yarn_kept.py).
                  'video/mp4': 'mp4',
                  'application/pdf': 'pdf'}

    @property
    def url(self):
        return f'/moods/media/{self.sha256}.{self.EXTENSIONS[self.mime]}'


class FaceLook(models.Model):
    """The faces the faces service found in a picture, asked once (services/faces.py): each one's
    box, in the picture's own pixels, and whose it looked like -- an offer, never a name."""

    media = models.OneToOneField(Media, models.CASCADE, primary_key=True, related_name='face_look')
    model = models.CharField(max_length=80)
    width = models.IntegerField()
    height = models.IntegerField()
    # [{'box': [x, y, w, h], 'match': {'person', 'similarity'} | None, 'candidates': [...]}], largest first.
    faces = models.JSONField(default=list)
    looked_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'face_looks'


class Tiding(models.Model):
    """A link someone put on Tidings from a message that has it (Justin, 20 Oct: "Promote to Tidings").

    The message stays where it was said; this says that its link is news, under what title (the page's
    own, as its preview card reads it, until someone says otherwise), and who thought so. What's said
    about it is its message's replies in the Mood, and the comments said on Tidings itself
    (TidingComment) -- the one discussion (services/tiding_links.py). Its tags are whoever promoted it's
    words; muted_in_mood quiets even the "new comment by" line a comment would leave there.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    message = models.ForeignKey(Message, models.CASCADE, related_name='tidings')
    url = models.URLField(max_length=2000)
    title = models.CharField(max_length=300, blank=True)
    tags = models.JSONField(default=list, blank=True)
    muted_in_mood = models.BooleanField(default=False)
    by = models.ForeignKey(ThinkingEntity, models.SET_NULL, null=True, blank=True, related_name='tidings')
    at = models.DateTimeField(auto_now_add=True)
    # The PickiPedia title its page has now, when the page has moved since it was promoted (Justin, #interfaces,
    # 13 Nov 2026: a page moved for a better headline). `url` stays as it was said, so the message's ★ and its
    # post still find their link; `address` is where the page is.
    moved_to = models.CharField(max_length=300, blank=True, default='')

    @property
    def address(self):
        """Where the link goes now: its PickiPedia page's new address if the page moved, else as it was said."""
        if not self.moved_to:
            return self.url
        from conversations.services.tiding_links import wiki_url
        return wiki_url(self.moved_to)

    class Meta:
        db_table = 'tidings'
        ordering = ['-at']
        # Each link of a message once: whoever promotes chooses which (Justin, 21 Oct: a message may hold
        # several links, more than one of them news). The message's ★ counts them all.
        constraints = [models.UniqueConstraint(fields=['message', 'url'], name='one_tiding_per_link')]


class TidingComment(models.Model):
    """Something said about a link on Tidings itself, not in its Mood (Justin, 21 Oct: "most people will
    choose to interact in the tidings interface"). A full comment no longer goes into the Mood as a
    reply; a short "new comment by …" line does, unless the link is muted. A comment may answer the
    link's message, one of the Mood's replies to it, or another comment here.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tiding = models.ForeignKey(Tiding, models.CASCADE, related_name='comments')
    by = models.ForeignKey(ThinkingEntity, models.SET_NULL, null=True, blank=True, related_name='tiding_comments')
    parent = models.ForeignKey('self', models.CASCADE, null=True, blank=True, related_name='replies')
    parent_message = models.ForeignKey(Message, models.CASCADE, null=True, blank=True, related_name='tiding_comments')
    text = models.TextField()
    at = models.DateTimeField(auto_now_add=True)
    # Changed since: 'edited' or 'deleted' (its words then '[deleted]', its replies kept), as a Mood message's
    # MessageChange says; what went is sealed to the recovery key (services/tiding_links.change_comment).
    changed = models.CharField(max_length=10, blank=True, default='')
    changed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'tiding_comments'
        ordering = ['at']


class TidingVote(models.Model):
    """One person's upvote of a link on Tidings, or of one comment in its discussion (Justin, 21 Oct:
    "upvote, too. More like HN"). A comment may be a message replying in the link's Mood, or a comment
    said on Tidings itself (TidingComment); a link's vote hangs on its Tiding. One vote each, ever;
    voting again takes it back.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tiding = models.ForeignKey(Tiding, models.CASCADE, null=True, blank=True, related_name='votes')
    message = models.ForeignKey(Message, models.CASCADE, null=True, blank=True, related_name='tidings_votes')
    comment = models.ForeignKey(TidingComment, models.CASCADE, null=True, blank=True, related_name='votes')
    by = models.ForeignKey(ThinkingEntity, models.CASCADE, related_name='tidings_votes')
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'tiding_votes'
        ordering = ['-at']
        constraints = [
            models.UniqueConstraint(fields=['tiding', 'by'], condition=models.Q(tiding__isnull=False),
                                    name='one_vote_per_tiding'),
            models.UniqueConstraint(fields=['message', 'by'], condition=models.Q(message__isnull=False),
                                    name='one_vote_per_comment'),
            models.UniqueConstraint(fields=['comment', 'by'], condition=models.Q(comment__isnull=False),
                                    name='one_vote_per_tiding_comment'),
        ]


class FaceName(models.Model):
    """Whose a face in a picture is, as someone here said (services/faces.py): the person, by
    their PickiPedia page's title, and who said so."""

    media = models.ForeignKey(Media, models.CASCADE, related_name='face_names')
    box = models.JSONField()  # one of its FaceLook's boxes
    person = models.CharField(max_length=120)
    by = models.ForeignKey(ThinkingEntity, models.SET_NULL, null=True, blank=True, related_name='faces_named')
    at = models.DateTimeField()

    class Meta:
        db_table = 'face_names'
        constraints = [models.UniqueConstraint(fields=['media', 'box'], name='one_name_per_face')]


class YarnClip(models.Model):
    """A Yarn clip kept here: its id on Yarn, and the copy of its video stored as Media.
    Fetched once, by the server (services/yarn_kept.py), so pressing ▶ doesn't send a
    browser to Yarn, whose Cloudflare stops people with a human check.

    Or a clip of our own, cut from a local file (`magenta.sh clips save`, views_auth.api_clip_make):
    `made_by` says whose, its id is ours (linked as /clips/<id>), and `caption` is its subtitle --
    played from here like a kept Yarn clip, with nowhere else to fall back to."""

    clip = models.UUIDField(primary_key=True)
    media = models.ForeignKey(Media, models.CASCADE, related_name='yarn_clips')
    # Its captioned GIF, the card's picture: kept too, as Yarn's Cloudflare stops it as it stops the video.
    still = models.ForeignKey(Media, models.SET_NULL, null=True, blank=True, related_name='yarn_stills')
    kept_at = models.DateTimeField(auto_now_add=True)
    made_by = models.ForeignKey('ThinkingEntity', models.SET_NULL, null=True, blank=True, related_name='clips_made')
    caption = models.TextField(blank=True, default='')

    class Meta:
        db_table = 'yarn_clips'


class MessageChange(models.Model):
    """An edit to something said in a Mood, or its deletion: who, and when --
    never what it said before (services/retract.py). The newest one stands."""

    message = models.OneToOneField(Message, models.CASCADE, primary_key=True, related_name='change')
    mood = models.ForeignKey('Mood', models.CASCADE, related_name='message_changes')
    kind = models.CharField(max_length=10)  # 'edited' or 'deleted'
    by = models.CharField(max_length=50)
    at = models.DateTimeField(auto_now=True, db_index=True)
    # Where it had already gone that can't be called back: agents a wake carried it to.
    reached = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = 'message_changes'


class SealedCopy(models.Model):
    """What an edit or deletion took out of a Mood, sealed to the recovery key
    (services/sealing.py): the server can't read it, nothing here deletes it,
    and whoever holds the key's private half can put it back (manage.py unseal,
    or the page). Who took it back and when are plain, so takebacks can be
    counted and limited. `digest` is the SHA-256 of exactly what was sealed --
    a random salt inside, so it gives nothing away -- and lets the page put
    back what it opened: only the very words that were sealed match it."""

    message_id = models.UUIDField(db_index=True)  # not a key: kept whatever happens to the message
    mood_slug = models.CharField(max_length=200)
    kind = models.CharField(max_length=10)  # 'deleted', 'edited', or 'replaced' (by a putting back)
    by = models.CharField(max_length=50, db_index=True)
    at = models.DateTimeField(auto_now_add=True, db_index=True)
    sealed = models.TextField()
    digest = models.CharField(max_length=64)

    class Meta:
        db_table = 'sealed_copies'


class Setting(models.Model):
    """
    One change to a knob: what was set, for which emergent in which Mood, by whom.

    The newest row for a (mood, emergent, key) is in force; the rest are its
    history, and so the audit trail -- rows are only ever added. A null
    mood means every Mood; a null emergent means every emergent (or, for a
    moderation key like 'banned', the person it names is in `emergent`). See
    conversations/services/settings.py for the knobs and how they resolve.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    mood = models.ForeignKey('Mood', models.CASCADE, null=True, blank=True, related_name='settings')
    emergent = models.ForeignKey(ThinkingEntity, models.CASCADE, null=True, blank=True, related_name='settings')
    key = models.CharField(max_length=40)
    value = models.JSONField()
    set_by = models.ForeignKey(ThinkingEntity, models.SET_NULL, null=True, blank=True, related_name='settings_set')
    note = models.CharField(max_length=200, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'settings'
        indexes = [models.Index(fields=['key', 'mood', 'emergent', 'created_at'])]

    def __str__(self):
        return f"{self.key}={self.value!r} ({self.mood_id or '*'}/{self.emergent_id or '*'})"



class HarnessModels(models.Model):
    """
    What an emergent's harness can run: every model it knows, by vendor, and
    whether the keys on the emergent's machine reach each vendor. Reported by
    the emergent's runner (poller/pi_harness.py `PiWaker.catalog`) when it
    starts, and replaced whole each time; the Mood's model menu is drawn
    from it. A report of the machine, not a setting anyone chose, so it is
    kept apart from Setting and its history.
    """

    emergent = models.OneToOneField(ThinkingEntity, models.CASCADE, primary_key=True, related_name='harness_models')
    harness = models.CharField(max_length=60, blank=True, default='')
    # [{'name': 'anthropic', 'usable': True, 'models': [['claude-opus-5-5', 1000000], ...]}, ...]
    vendors = models.JSONField(default=list)
    reported_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'harness_models'

    def __str__(self):
        return f"{self.emergent_id}: {self.harness}, {len(self.vendors)} vendors"

class PlanWindow(models.Model):
    """
    How much of one of the Claude plan's rolling windows was used, as Claude Code said with a turn's
    rate_limit_event: the 5-hour and the weekly, each a fraction of its cap (Justin, #usage, 28 Oct: "every
    anthropic use is a percentage of our rolling limits, whereas the openrouter usage is literally metered in
    dollars"). One row per window per change, so the prompts page can draw the meter over time. The plan is
    the account's, not one emergent's: `emergent` says whose turn reported it.
    """

    window = models.CharField(max_length=40)          # 'five_hour', 'seven_day', ... as Claude Code names it
    utilization = models.FloatField()                 # 0-1, past 1 when usage runs past the cap
    resets_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=40, blank=True, default='')
    emergent = models.CharField(max_length=60, blank=True, default='')
    info = models.JSONField(default=dict)             # what Claude Code said, whole
    at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = 'plan_windows'
        indexes = [models.Index(fields=['window', 'at'])]


class BundleRecord(models.Model):
    """
    The instructions a turn was given (poller/instructions.py), as its runner sent
    them: not the text but its parts -- the bundle's own words, and in each
    layer's place a PickiPedia page and revision -- and the text's sha256.
    Joining the revisions' texts back in rebuilds it (instructions.rebuilt),
    and the sha256 proves the rebuild. Each is one bundle action: asked for,
    made, and handed to a harness that started with it (delivered_at; none,
    it never did). Justin, magent-self, 2026-10-24.
    """

    id = models.UUIDField(primary_key=True)  # the runner's, in the bundle's <instructions bundle="..."> tag
    emergent = models.CharField(max_length=60, db_index=True)
    mood = models.CharField(max_length=200, blank=True, default='', db_index=True)
    session_id = models.CharField(max_length=80, blank=True, default='')
    harness = models.CharField(max_length=60, blank=True, default='')
    requested_at = models.DateTimeField(db_index=True)
    produced_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    block = models.BigIntegerField(null=True, blank=True)
    sha256 = models.CharField(max_length=64)
    parts = models.JSONField(default=list)      # [str | {'page', 'revision'}]
    transform = models.CharField(max_length=200, blank=True, default='')
    stamps = models.JSONField(default=dict)     # Bundle.stamps(): each layer's page, revision, editor, problem
    commit = models.CharField(max_length=40, blank=True, default='')
    error = models.CharField(max_length=300, blank=True, default='')  # why the recovery instructions stood in
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'bundle_records'
        ordering = ['-requested_at']

    def __str__(self):
        return f"{self.emergent} in {self.mood or '(no Mood)'} at {self.requested_at:%Y-%m-%d %H:%M:%S}: {self.sha256[:12]}"

    def pages(self):
        """[{'page', 'revision'}] in the order the bundle has them."""
        return [part for part in self.parts if not isinstance(part, str)]


class WikiHookRun(models.Model):
    """One run of a wiki hook (services/wiki_hooks.py): a page changed on PickiPedia, and what was done here.
    The log /wiki-hooks/ shows (Justin, 6 Nov 2026: "that all gets logged... somewhere")."""
    title = models.CharField(max_length=300)
    revid = models.IntegerField(null=True, blank=True)
    user = models.CharField(max_length=120, blank=True, default='')
    hook = models.CharField(max_length=40)
    via = models.CharField(max_length=10)       # 'push' (told by PickiPedia) or 'sweep' (found by the minute sweep)
    took_ms = models.IntegerField(default=0)
    result = models.CharField(max_length=300, blank=True, default='')
    failed = models.BooleanField(default=False)
    at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = 'wiki_hook_runs'
        ordering = ['-at']

    def __str__(self):
        return f"{self.hook} on {self.title} ({self.via}) at {self.at:%Y-%m-%d %H:%M:%S}"


class MergeOrder(models.Model):
    """A merge order signed with a person's SSH key, kept until githouse fetches it (Cryptograss:Moods/ramp/Plan,
    section 8; services/merge_orders.py). memory-lane only carries it: githouse checks the signature, the nonce
    and the brakes itself, so repo, branch and by here are what the order claims, not what anyone checked."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.TextField()
    signature = models.TextField()
    nonce = models.CharField(max_length=64, db_index=True)   # not unique: a forgery mustn't take a real order's place
    repo = models.CharField(max_length=64)
    branch = models.CharField(max_length=200)
    by = models.CharField(max_length=60)
    pressed = models.CharField(max_length=60, blank=True, default='')   # the merge button: whose press, if by is memory-lane
    expires = models.BigIntegerField()                       # unix time, as the order says
    mood = models.CharField(max_length=200, blank=True, default='')
    received_at = models.DateTimeField(auto_now_add=True, db_index=True)
    announced_at = models.DateTimeField(null=True, blank=True)   # when its merge was said in its Mood: once

    class Meta:
        db_table = 'merge_orders'
        ordering = ['received_at']

    def __str__(self):
        return f"{self.repo}:{self.branch} by {self.by} ({self.nonce[:12]})"


class Thumb(models.Model):
    """A 👍 on a piece of work (Cryptograss:Moods/ramp/Plan, section 8): one person liked this commit of it. A
    signal only: githouse never asks for one, since it is only memory-lane's say-so. It's on a commit, so once
    the branch moves it's shown as on an older one (services/thumbs.py)."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    repo = models.CharField(max_length=64)
    branch = models.CharField(max_length=200)
    commit = models.CharField(max_length=40)
    by = models.CharField(max_length=60)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'ramp_thumbs'
        ordering = ['at']
        constraints = [models.UniqueConstraint(fields=['repo', 'branch', 'commit', 'by'], name='one_thumb_a_commit')]
        indexes = [models.Index(fields=['repo', 'branch'])]

    def __str__(self):
        return f"👍 {self.repo}:{self.branch} {self.commit[:8]} by {self.by}"


class WorkTiding(models.Model):
    """A piece of work's page to talk about it (Cryptograss:Moods/ramp/Plan, section 9; services/work_pages.py): a
    Tiding, so its comments, replies in the Mood and @asks are Tidings' own, anchored on a 'work' line in the
    work's Mood. One per <repo>:<branch>, made the first time someone opens it from the ramp."""
    tiding = models.OneToOneField(Tiding, models.CASCADE, primary_key=True, related_name='work')
    repo = models.CharField(max_length=64)
    branch = models.CharField(max_length=200)
    number = models.IntegerField(null=True, blank=True)   # its pull request, if it had one when opened

    class Meta:
        db_table = 'ramp_work_tidings'
        constraints = [models.UniqueConstraint(fields=['repo', 'branch'], name='one_page_a_work')]

    def __str__(self):
        return f"{self.repo}:{self.branch}"


# ============================================================================
# Import Tracking Constants
# ============================================================================

# Model types to track during imports (used by import commands and tests)
TYPES_TO_TRACK = (Message, ContextHeap, ThinkingEntity, CompactingAction, ToolUse, ToolResult, Thought)


class DeployNeed(models.Model):
    """
    One reason a server wants a deploy: the standing list, a server's rows the values of Justin's dict
    (#ramp, 10 Dec 2026: "a standing dict, where the keys are server and the values are tuples of branch
    names or other reasons why a deploy is needed. And then, when a deploy occurs, it systemically clears
    that list."). services/deploy_needs.py writes and clears them; nothing else does.

    kind is 'merged' (a merge landed on something the server runs), 'branch' (wanted once that branch
    merges: not yet owed, so a deploy before the merge leaves it standing) or 'reason' (anything else,
    in words). A row is cleared, never deleted: cleared_by says which deploy, or which person, did it.
    """

    KINDS = (('merged', 'merged'), ('branch', 'branch'), ('reason', 'reason'))

    server = models.CharField(max_length=32, db_index=True)
    kind = models.CharField(max_length=8, choices=KINDS)
    key = models.CharField(max_length=255, help_text='What makes this need itself, with server: written twice, kept once')
    repo = models.CharField(max_length=64, blank=True, default='')
    branch = models.CharField(max_length=200, blank=True, default='')
    commit = models.CharField(max_length=40, blank=True, default='', help_text='A merged need: the merge commit')
    reason = models.TextField(blank=True, default='')
    who = models.CharField(max_length=64, blank=True, default='', help_text='Who asked, or whose work merged')
    mood = models.CharField(max_length=120, blank=True, default='', help_text='Where it was asked')
    source = models.CharField(max_length=80, blank=True, default='',
                              help_text="'githouse', 'ask:<message id>', 'todo:<mood>' or 'person'")
    arose_at = models.DateTimeField(db_index=True, help_text='When the need arose: the merge, or the ask')
    cleared_at = models.DateTimeField(null=True, blank=True, db_index=True)
    cleared_by = models.CharField(max_length=200, blank=True, default='')

    class Meta:
        db_table = 'deploy_needs'
        ordering = ['server', 'arose_at']
        # Once while it stands: the same words asked again after a deploy cleared them are a new need (re, #ramp,
        # 10 Dec). What's read again on every pass (an ask, a to-do item, a merge) finds its own row in any state.
        constraints = [models.UniqueConstraint(fields=['server', 'key'], condition=models.Q(cleared_at__isnull=True),
                                               name='deploy_need_once')]

    def __str__(self):
        what = f'{self.repo}:{self.branch}' if self.branch else (self.reason[:60] or self.commit[:12])
        return f"{self.server} needs a deploy: {what}{' (cleared)' if self.cleared_at else ''}"


class WakePin(models.Model):
    """
    One press of an emergent's pill in voice mode: from now, everything `person` posts in `mood` wakes
    `emergent`, as an @mention of it would (with its tools, if their mention would give them), until pressed
    again or `until` (Justin, #ramp, 11 Dec 2026, driving: memos heard as "at magenta" woke nobody with tools;
    "leave it on for a whole session"). Rows are only added: the newest for a (person, mood, emergent) is in
    force, and the rest say when each was on (services/wake_pins.py), so a post is judged by its own moment.
    """

    person = models.CharField(max_length=64)
    mood = models.CharField(max_length=120)
    emergent = models.CharField(max_length=64)
    on = models.BooleanField()
    until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = 'wake_pins'
        indexes = [models.Index(fields=['emergent', 'created_at'])]


class WakeLoan(models.Model):
    """
    Waking lent to a person who signs in with PickiPedia: from `created_at` until `until`, what they post from a
    PickiPedia sign-in wakes an @emergent as an SSH-key sign-in's mention would -- look-only, or with its full tools
    if `tools` (services/wake_loans.py; Justin, #ops, 14 Dec 2026: a day at most, and tools too). `lent_by` signed
    in with an SSH key. Rows are only added: the newest for a person is in force; `on` False takes a loan back.
    """

    person = models.CharField(max_length=64)
    lent_by = models.CharField(max_length=64)
    on = models.BooleanField()
    tools = models.BooleanField(default=False)
    until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = 'wake_loans'
        indexes = [models.Index(fields=['person', 'created_at'])]



class DeployWatch(models.Model):
    """
    Someone waiting to be told when a candidate branch has merged and every server it goes to has deployed it
    (Justin, #interfaces, 20 Dec 2026: "sometimes somebody is working on something, and then they hit a point
    where they're waiting for someone else to merge-and-redeploy"). services/deploy_watches.py keeps them.

    servers are the boxes the branch goes to, read when the watch is made; none (a repository no box runs) means
    merged is the end of it. done_at is when it was told, and outcome what: 'deployed', 'merged' or 'closed'. A
    watch let go of unfinished is deleted: there's nothing to keep.
    """

    person = models.CharField(max_length=64)
    repo = models.CharField(max_length=64)
    branch = models.CharField(max_length=200)
    mood = models.CharField(max_length=120, blank=True, default='', help_text='Where they asked: where it is said')
    servers = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    done_at = models.DateTimeField(null=True, blank=True, db_index=True)
    outcome = models.CharField(max_length=16, blank=True, default='')
    said = models.UUIDField(null=True, blank=True, help_text='The message in the Mood that told them')

    class Meta:
        db_table = 'deploy_watches'
        indexes = [models.Index(fields=['repo', 'branch']), models.Index(fields=['person', 'done_at'])]
        constraints = [models.UniqueConstraint(fields=['person', 'repo', 'branch'], condition=models.Q(done_at__isnull=True),
                                               name='deploy_watch_once')]

    def __str__(self):
        return f"{self.person} waits on {self.repo}:{self.branch}{f' ({self.outcome})' if self.outcome else ''}"
