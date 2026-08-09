"""baseline: schema as it stood before migrations were tracked

Revision ID: 8a3b6a70a98f
Revises:
Create Date: captured from the development database

This revision reconstructs the six tables that already existed when Alembic was
adopted. The development database is stamped at this revision, so it is skipped
there; a fresh database runs it and arrives at the same starting point.

The original migration files were never committed — .gitignore excluded the
alembic directory — so the history behind this point is lost. Rather than invent
it, the DDL here was captured verbatim from the live schema with
SHOW CREATE TABLE, which makes it exact rather than merely plausible.

It is raw MySQL DDL for the same reason: it reproduces the real schema, charset
and collation precisely, including choices Alembic's renderer would normalise
away. This project targets MySQL only.
"""

from alembic import op

revision = "8a3b6a70a98f"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # --- users ---
    op.execute("""
    CREATE TABLE `users` (
      `user_id` varchar(36) NOT NULL,
      `username` varchar(50) NOT NULL,
      `role` varchar(50) NOT NULL,
      `email` varchar(100) NOT NULL,
      `password` varchar(100) DEFAULT NULL,
      `device_token` varchar(255) DEFAULT NULL,
      `google_oauth_id` varchar(100) DEFAULT NULL,
      `login_type` varchar(20) NOT NULL,
      PRIMARY KEY (`user_id`),
      UNIQUE KEY `user_id` (`user_id`),
      UNIQUE KEY `username` (`username`),
      UNIQUE KEY `email` (`email`),
      UNIQUE KEY `google_oauth_id` (`google_oauth_id`)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """)

    # --- foods ---
    op.execute("""
    CREATE TABLE `foods` (
      `food_id` varchar(36) NOT NULL,
      `image_url` varchar(100) DEFAULT NULL,
      `name` varchar(50) NOT NULL,
      `macro_nutrient` varchar(50) NOT NULL,
      `meal_type` enum('BREAKFAST','SUPPER_OR_LUNCH','FRUIT','BEVERAGE','SIDE_DISH') NOT NULL,
      `allergens` json DEFAULT NULL,
      `dietary_tags` json DEFAULT NULL,
      `suitable_for_conditions` json DEFAULT NULL,
      `reference_portion_grams` int NOT NULL DEFAULT '100' COMMENT 'Reference portion size in grams (default 100g). All calorie data is per this amount.',
      PRIMARY KEY (`food_id`),
      UNIQUE KEY `food_id` (`food_id`),
      UNIQUE KEY `name` (`name`)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """)

    # --- calories ---
    op.execute("""
    CREATE TABLE `calories` (
      `calorie_id` varchar(36) NOT NULL,
      `food_id` varchar(36) NOT NULL,
      `total` int NOT NULL,
      `breakdown` json NOT NULL,
      PRIMARY KEY (`calorie_id`),
      UNIQUE KEY `calorie_id` (`calorie_id`),
      UNIQUE KEY `food_id` (`food_id`),
      CONSTRAINT `calories_ibfk_1` FOREIGN KEY (`food_id`) REFERENCES `foods` (`food_id`)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """)

    # --- user_metrics ---
    op.execute("""
    CREATE TABLE `user_metrics` (
      `metrics_id` varchar(36) NOT NULL,
      `user_id` varchar(36) NOT NULL,
      `gender` varchar(10) NOT NULL COMMENT '''male'' or ''female''',
      `age` int NOT NULL,
      `weight_kg` float NOT NULL,
      `height_cm` float NOT NULL,
      `body_fat_percentage` float NOT NULL COMMENT 'Body fat percentage',
      `activity_level` varchar(20) NOT NULL COMMENT 'Activity level',
      `calculated_tdee` float DEFAULT NULL COMMENT 'Total Daily Energy Expenditure',
      `is_current` tinyint(1) NOT NULL DEFAULT '1' COMMENT 'Only one metric record per user should be current',
      `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
      `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
      PRIMARY KEY (`metrics_id`),
      UNIQUE KEY `metrics_id` (`metrics_id`),
      KEY `idx_user_metrics_user_current` (`user_id`,`is_current`),
      CONSTRAINT `user_metrics_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`user_id`) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """)

    # --- meal_plan ---
    op.execute("""
    CREATE TABLE `meal_plan` (
      `meal_plan_id` varchar(36) NOT NULL,
      `user_id` varchar(36) NOT NULL,
      `members` json NOT NULL,
      `meal_plan` json NOT NULL,
      PRIMARY KEY (`meal_plan_id`),
      UNIQUE KEY `meal_plan_id` (`meal_plan_id`),
      KEY `user_id` (`user_id`),
      CONSTRAINT `meal_plan_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`user_id`) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """)

    # --- notifications ---
    op.execute("""
    CREATE TABLE `notifications` (
      `notification_id` varchar(36) NOT NULL,
      `user_id` varchar(36) NOT NULL,
      `notifications_enabled` tinyint(1) NOT NULL,
      `time_before_meals` int NOT NULL,
      `frequency_before_meals` int NOT NULL,
      `notification_for` json NOT NULL,
      `scheduled_jobs` json DEFAULT NULL,
      PRIMARY KEY (`notification_id`),
      UNIQUE KEY `notification_id` (`notification_id`),
      KEY `user_id` (`user_id`),
      CONSTRAINT `notifications_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`user_id`) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS `notifications`")
    op.execute("DROP TABLE IF EXISTS `meal_plan`")
    op.execute("DROP TABLE IF EXISTS `user_metrics`")
    op.execute("DROP TABLE IF EXISTS `calories`")
    op.execute("DROP TABLE IF EXISTS `foods`")
    op.execute("DROP TABLE IF EXISTS `users`")
