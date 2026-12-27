import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { BrandFooter } from "./components/BrandFooter";
import { Navbar } from "./components/Navbar";
import { ProtectedRoute } from "./components/ProtectedRoute";
import { AuthProvider } from "./context/AuthContext";
import { AdminPage } from "./pages/AdminPage";
import { AskMatchAiPage } from "./pages/AskMatchAiPage";
import { AuthPage } from "./pages/AuthPage";
import { HomePage } from "./pages/HomePage";
import { LeaderboardPage } from "./pages/LeaderboardPage";
import { LiveScoresPage } from "./pages/LiveScoresPage";
import { MatchCentrePage } from "./pages/MatchCentrePage";
import { MatchExplorerPage } from "./pages/MatchExplorerPage";
import { RealMatchCentrePage } from "./pages/RealMatchCentrePage";
import { SeriesDetailPage, SeriesPage } from "./pages/SeriesPage";
import { StatisticsPage } from "./pages/StatisticsRankingsPages";
import {
  PlayerProfilePage,
  PlayersPage,
  TeamProfilePage,
  TeamsPage,
} from "./pages/TeamsPlayersPages";

export function App() {
  return (
    <BrowserRouter>
      <AuthProvider>
        <div className="flex min-h-screen flex-col">
          <Navbar />
          <div className="flex-1">
            <Routes>
            <Route path="/" element={<HomePage />} />
            <Route path="/live" element={<LiveScoresPage key="live" mode="live" />} />
            <Route path="/schedule" element={<LiveScoresPage key="schedule" mode="schedule" />} />
            <Route path="/results" element={<LiveScoresPage key="results" mode="results" />} />
            <Route path="/series" element={<SeriesPage />} />
            <Route path="/series/:seriesId" element={<SeriesDetailPage />} />
            <Route path="/teams" element={<TeamsPage />} />
            <Route path="/teams/:teamId" element={<TeamProfilePage />} />
            <Route path="/players" element={<PlayersPage />} />
            <Route path="/players/:playerId" element={<PlayerProfilePage />} />
            <Route path="/statistics" element={<StatisticsPage />} />
            {/* Unsupported feeds redirect cleanly until legitimate data sources are connected. */}
            <Route path="/rankings" element={<Navigate to="/" replace />} />
            <Route path="/news" element={<Navigate to="/" replace />} />
            <Route path="/videos" element={<Navigate to="/" replace />} />
            <Route path="/ask-ai" element={<AskMatchAiPage />} />
            <Route path="/explore" element={<MatchExplorerPage />} />
            <Route path="/cricket/:matchId" element={<RealMatchCentrePage />} />
            <Route path="/login" element={<AuthPage mode="login" />} />
            <Route path="/signup" element={<AuthPage mode="signup" />} />
            <Route path="/leaderboard" element={<LeaderboardPage />} />
            <Route path="/matches/:matchId" element={<MatchCentrePage />} />
            <Route
              path="/admin"
              element={
                <ProtectedRoute requireAdmin>
                  <AdminPage />
                </ProtectedRoute>
              }
            />
            <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </div>
          <BrandFooter />
        </div>
      </AuthProvider>
    </BrowserRouter>
  );
}
