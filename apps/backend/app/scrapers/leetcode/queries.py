"""All LeetCode GraphQL queries. Structures are copied from the tested scripts.

LeetCode's GraphQL API is undocumented and may change; keep every query here so
it can be updated in one place.
"""

# Public
PROFILE_QUERY = """
query userProfile($username: String!) {
    matchedUser(username: $username) {
        username
        profile {
            realName
            userAvatar
            countryName
            ranking
            reputation
            aboutMe
        }
        submitStats: submitStatsGlobal {
            acSubmissionNum {
                difficulty
                count
                submissions
            }
            totalSubmissionNum {
                difficulty
                count
                submissions
            }
        }
        languageProblemCount {
            languageName
            problemsSolved
        }
        tagProblemCounts {
            advanced {
                tagName
                tagSlug
                problemsSolved
            }
            intermediate {
                tagName
                tagSlug
                problemsSolved
            }
            fundamental {
                tagName
                tagSlug
                problemsSolved
            }
        }
    }
    allQuestionsCount {
        difficulty
        count
    }
}
"""

# Public
CALENDAR_QUERY = """
query userCalendar($username: String!, $year: Int!) {
    matchedUser(username: $username) {
        userCalendar(year: $year) {
            activeYears
            streak
            totalActiveDays
            submissionCalendar
        }
    }
}
"""

# Authenticated. Returns the progress of the SIGNED-IN user: it takes no username.
SOLVED_PROBLEMS_QUERY = """
query userProgressQuestionList($filters: UserProgressQuestionListInput) {
    userProgressQuestionList(filters: $filters) {
        totalNum
        questions {
            frontendId
            title
            titleSlug
            difficulty
            lastSubmittedAt
            topicTags {
                name
            }
        }
    }
}
"""

# Authenticated. The SIGNED-IN user's full submission history (takes no username):
# this is the query behind the website's /submissions/ page. The public
# recentSubmissionList feed is hard-capped at 20 rows and is not used; this one
# pages the whole history. The server returns at most 20 rows per request and
# ignores larger limits, so the walk advances by `offset` one page at a time.
SUBMISSION_LIST_QUERY = """
query submissionList($offset: Int!, $limit: Int!, $questionSlug: String) {
    submissionList(offset: $offset, limit: $limit, questionSlug: $questionSlug) {
        hasNext
        submissions {
            id
            statusDisplay
            lang
            timestamp
            title
            titleSlug
            frontendId
        }
    }
}
"""

# Authenticated. Used to confirm whose session this is (see SOLVED_PROBLEMS_QUERY).
# NOTE: not part of the original tested scripts; verify with the live test.
USER_STATUS_QUERY = """
query globalData {
    userStatus {
        isSignedIn
        username
    }
}
"""

# Public. Both root fields take a username; one request returns the current
# contest standing and the per-contest history. `userContestRanking` is null for
# users who never entered a contest. The history also lists contests the user
# registered for but did not attend (`attended: false`).
# NOTE: field names come from LeetCode's public GraphQL schema; verify with the live test.
CONTEST_QUERY = """
query userContest($username: String!) {
    userContestRanking(username: $username) {
        attendedContestsCount
        rating
        globalRanking
        totalParticipants
        topPercentage
        badge {
            name
        }
    }
    userContestRankingHistory(username: $username) {
        attended
        rating
        ranking
        contest {
            title
            startTime
        }
    }
}
"""