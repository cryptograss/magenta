"""Start each agent's task whose schedule has come round (services/tasks.py). Run every minute, from cron."""

from django.core.management.base import BaseCommand

from conversations.models import ThinkingEntity
from conversations.services import alarms, ramp_conflicts, scene_tips, task_answers, tasks


class Command(BaseCommand):
    help = "Start the agents' tasks that are due (their PickiPedia pages' schedules)"

    def handle(self, *args, **options):
        agents = ThinkingEntity.objects.filter(is_biological_human=False).values_list('name', flat=True)
        for agent, task, what in tasks.due(sorted(agents)):
            said = what if isinstance(what, str) else f"{what.content['state']} in {what.mood_slug}"
            self.stdout.write(f"{agent} {task or ''}: {said}")
        # Each task's answer, once its turn is over, written to its run page (services/task_answers.py).
        for title, outcome in task_answers.publish_due():
            self.stdout.write(f"run page {title}: {outcome}")
        # main or production failing its tests after a merge is an alarm too (services/alarms.py).
        for stage, state in alarms.deploy_tests():
            self.stdout.write(f"tests {stage}: {state}")
        # A Jenkins check that stays red wakes its task, and #ops hears what it needs (services/alarms.py).
        for stage, what in alarms.still_red():
            said = what if isinstance(what, str) else f"{what.content['state']} in {what.mood_slug}"
            self.stdout.write(f"alarm {stage}: {said}")
        for stage, kind in alarms.speak():
            self.stdout.write(f"alarm {stage}: said {kind}")
        # A candidate branch that conflicts wakes its author in its Mood, once per head (services/ramp_conflicts.py).
        for ref, what in ramp_conflicts.due():
            said = what if isinstance(what, str) else f"{what.content['state']} in {what.mood_slug}"
            self.stdout.write(f"conflict {ref}: {said}")
        # A tip left on a scene's page wakes blu to read it, once a day per tip (services/scene_tips.py).
        for tips, what in scene_tips.due():
            said = what if isinstance(what, str) else f"{what.content['state']} in {what.mood_slug}"
            self.stdout.write(f"scene tips {', '.join(tips) or '-'}: {said}")
        # Videos dropped off, moved along whether or not anyone has the page open (dropoff/along.py).
        from dropoff import along
        moved = along.move(seconds=40)
        if moved:
            self.stdout.write(f"drop-off: {moved} moved along")
