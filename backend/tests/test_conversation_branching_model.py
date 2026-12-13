import unittest

from sqlalchemy import create_engine, delete, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import Base
from app.models import Conversation, Message, Project, User


class ConversationBranchingModelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite://")

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record) -> None:
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        user = User(
            username="branch-user",
            email="branch@example.com",
            password_hash="test-hash",
        )
        self.db.add(user)
        self.db.flush()
        self.project = Project(
            user_id=user.id,
            name="Branching project",
            mode="documentation",
            source_type="uploaded_file",
            source_location="storage://source",
            status="pending",
        )
        self.db.add(self.project)
        self.db.commit()

    def tearDown(self) -> None:
        self.db.close()
        with self.engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            Base.metadata.drop_all(connection)
        self.engine.dispose()

    def test_main_and_branch_relationships_are_unambiguous(self) -> None:
        main = Conversation(project_id=self.project.id, title="Main")
        self.db.add(main)
        self.db.flush()
        parent_message = Message(
            conversation_id=main.id,
            role="assistant",
            content="Original answer",
        )
        self.db.add(parent_message)
        self.db.flush()

        branch = Conversation(
            project_id=self.project.id,
            title="Branch",
            parent_conversation_id=main.id,
            parent_message_id=parent_message.id,
        )
        self.db.add(branch)
        self.db.commit()
        self.db.refresh(branch)

        self.assertIsNone(main.parent_conversation)
        self.assertIsNone(main.parent_message)
        self.assertEqual(branch.parent_conversation.id, main.id)
        self.assertEqual(branch.parent_message.id, parent_message.id)
        self.assertIn(branch, main.branches)
        self.assertIn(branch, parent_message.branch_conversations)
        self.assertEqual(main.messages, [parent_message])

    def test_parent_conversation_deletion_cascades_through_branch_messages(self) -> None:
        main = Conversation(project_id=self.project.id, title="Main")
        self.db.add(main)
        self.db.flush()
        parent_message = Message(
            conversation_id=main.id,
            role="assistant",
            content="Original answer",
        )
        branch = Conversation(
            project_id=self.project.id,
            title="Branch",
            parent_conversation=main,
            parent_message=parent_message,
        )
        branch_message = Message(
            conversation=branch,
            role="user",
            content="Follow-up",
        )
        self.db.add_all([parent_message, branch, branch_message])
        self.db.commit()
        main_id, branch_id = main.id, branch.id
        message_ids = [parent_message.id, branch_message.id]

        self.db.execute(delete(Conversation).where(Conversation.id == main_id))
        self.db.commit()
        self.db.expire_all()

        self.assertIsNone(self.db.get(Conversation, main_id))
        self.assertIsNone(self.db.get(Conversation, branch_id))
        self.assertEqual(
            self.db.scalars(
                select(Message.id).where(Message.id.in_(message_ids))
            ).all(),
            [],
        )

    def test_parent_fields_must_both_be_null_or_both_be_populated(self) -> None:
        main = Conversation(project_id=self.project.id, title="Main")
        self.db.add(main)
        self.db.commit()
        self.assertIsNone(main.parent_conversation_id)
        self.assertIsNone(main.parent_message_id)

        invalid_branch = Conversation(
            project_id=self.project.id,
            title="Invalid branch",
            parent_conversation_id=main.id,
        )
        self.db.add(invalid_branch)
        with self.assertRaises(IntegrityError):
            self.db.commit()
        self.db.rollback()
