-- Phase 4: remember which review message belongs to a profile-correction request.
ALTER TABLE profile_change_requests ADD COLUMN review_message_id INTEGER;
CREATE INDEX idx_pcr_message ON profile_change_requests(review_message_id);
