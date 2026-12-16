from django.conf import settings

# The databases Whirly's tests touch: magenta's, and Whirly's own where settings name one.
DATABASES = {'default'} | ({'whirly'} & set(settings.DATABASES))
