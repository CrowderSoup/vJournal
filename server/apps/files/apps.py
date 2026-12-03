from django.apps import AppConfig


class FilesConfig(AppConfig):
    name = "apps.files"
    label = "files"

    def ready(self):
        from django.db.models.signals import post_delete, post_save

        from .models import Collection, File, Folder, Share, Tag
        from .sharing import forget_visible_files

        for model in (Collection, File, Folder, Share, Tag):
            for signal in (post_save, post_delete):
                signal.connect(
                    forget_visible_files,
                    sender=model,
                    weak=False,
                    dispatch_uid=f"forget-visible-files-{signal is post_save}-{model.__name__}",
                )
